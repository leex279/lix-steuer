"""The real start page in a temporary installation, with a made-up archive, reader and tasks behind it.

Started by page.mjs, which gives one command per line on stdin, for example {"do": "judge", "number": 7, "year": 2025},
and reads one answer per line. Nothing here reaches a real installation, opens a window or starts a real task.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
KEY, NAME = "ein-ausgedachter-schluessel-fuer-tests", "Steuer Musterstadt"
READ, EXCEL = 1, 2

if sys.argv[1:2] == ["--aufgabe"]:  # stands for the program of every task
    from steuer import settings

    print(" ".join(sys.argv[2:]), flush=True)
    if sys.argv[2] == "update":
        for done in (4, 9, 13):
            print(f"\r{done} von 13 MB", end="", flush=True)
            time.sleep(1.1)
        raise SystemExit(0 if (settings.load().data_dir / "echt").exists() else 1)
    time.sleep(1.5 if sys.argv[2] == "up" else 0.4)  # the page looks once a second and has to see this step
    if sys.argv[2:] == ["excel", "bericht"]:
        (settings.load().dir("REPORT_DIR") / "Steuer-2025.xlsx").write_bytes(b"x")
    raise SystemExit(0)

os.environ.pop("STEUER_IM_CONTAINER", None)
HOME = Path(tempfile.mkdtemp(prefix="startseite-"))
os.environ["STEUER_ENV"] = str(HOME / ".env")  # before anything reads a setting

from test_report import FIELD_IDS, OPTIONS, FakePaperless, landlord  # noqa: E402
from test_startpage import free_port  # noqa: E402

from steuer import checks, doctor, jobs, model, properties, provision, settings, startpage, suggest, update  # noqa: E402
from steuer.reader import State  # noqa: E402


def now() -> str:
    return datetime.now().astimezone().isoformat()


class World(FakePaperless):
    """Everything behind the page. The public methods are the commands."""

    def __init__(self) -> None:
        super().__init__()
        self._tasks: list[dict] = []
        self._opened: list[str] = []
        self._ages: dict[str, int] = {}  # seconds that a file lies in the folder already
        self._down, self._reader = False, State(None, None, None)
        self._houses = [{"id": f"opt{i}", "label": name} for i, name in enumerate(OPTIONS[model.OBJEKT])]
        self._boxes = [
            {"id": 1, "name": "belege@musterstadt.example", "username": "belege@musterstadt.example",
             "imap_server": "imap.gmx.net", "imap_port": 993},
        ]  # fmt: skip
        self._lock = threading.Lock()

    # commands

    def landlord(self, waiting: bool = False) -> None:
        """Four properties with a year of documents, some of them waiting for the person."""
        source = landlord()
        self.senders, self.documents = source.senders, source.documents
        asks = {"field": FIELD_IDS[model.STATUS], "value": f"opt{model.STATES.index(model.PRUEFEN)}"}
        if not waiting:
            self.documents = [d for d in self.documents if asks not in d["custom_fields"]]
        for d in self.documents:
            d |= {"modified": d["added"], "original_file_name": f"{d['id']}.pdf", "notes": []}

    def drop(self, name: str, minutes: int = 0) -> None:
        (settings.load().dir("INBOX_DIR") / name).write_bytes(b"x")
        self._ages[name] = minutes * 60

    def task(self, name: str, status: str, folder: bool = True, **result) -> None:
        """The newest task of this name, or a new one."""
        task = next((t for t in reversed(self._tasks) if t["input_data"]["filename"] == name), None)
        if not task or task["date_done"]:
            task = {"task_id": f"t{len(self._tasks)}", "task_type": "consume_file", "date_created": now(),
                    "trigger_source": "folder_consume" if folder else "api_upload", "input_data": {"filename": name},
                    "date_started": None, "date_done": None, "result_data": None}  # fmt: skip
            self._tasks.append(task)
        task["status"] = status
        if status == "started":
            task["date_started"] = now()
        if status in ("success", "failure"):
            task |= {"date_done": now(), "result_data": result}

    def store(self, name: str, sender: str = "", task: bool = True, text: str = "") -> int:
        """The archive has taken a file: it is gone from the folder and waits for the reader."""
        number = 1 + max((d["id"] for d in self.documents), default=100)
        self.add("2025-03-14", sender, name)
        self.documents[-1] |= {"id": number, "added": now(), "modified": now(), "original_file_name": name, "notes": [],
                               "tags": [READ], "correspondent": None, "content": text}  # fmt: skip
        for file in settings.load().dir("INBOX_DIR").iterdir():
            if file.name == name:
                file.unlink()
        if task:
            self.task(name, "success", document_id=number)
        return number

    def reader(self, number: int | None = None, paused: int = 0, off: bool = False) -> None:
        pause = datetime.now().astimezone() + timedelta(minutes=paused) if paused else None
        self._reader = None if off else State(number, datetime.now().astimezone() if number else None, pause)

    def read(self, number: int, sender: str) -> None:
        if sender not in self.senders:
            self.senders.append(sender)
        self._row(number).update(tags=[], correspondent=self.senders.index(sender) + 1, modified=now())

    def judge(self, number: int, status: str = model.AUTO, category: str = "Vermietung Instandhaltung",
              place: str | None = "Lindenstraße 12", gross: str | None = "386.75", year: int = 2025,
              type: str = model.RECHNUNG, reason: str = "") -> None:  # fmt: skip
        values = {model.STATUS: status, model.KATEGORIE: category, model.OBJEKT: place, model.BRUTTO: gross,
                  model.JAHR: year}  # fmt: skip
        row = self._row(number)
        options = {n: {o["label"]: o["id"] for o in f["extra_data"]["select_options"]} for n, f in self._made().items()}
        row["custom_fields"] = [
            {
                "field": FIELD_IDS[n],
                "value": options[n][v] if options[n] and v else f"EUR{v}" if n == model.BRUTTO else v,
            }
            for n, v in values.items()
            if v is not None
        ]
        row |= {"document_type": model.DOCUMENT_TYPES.index(type) + 1, "modified": now()}
        if reason:
            row["notes"].append({"id": len(row["notes"]) + 1, "note": f"{startpage.desk.worker.NOTE} {reason}"})

    def rename(self, old: str, new: str) -> None:
        """A property gets another name, as if somebody had done it somewhere else."""
        entry = next(o for o in properties.read(properties.file())["objekte"] if o["name"] == old)
        option = next(o["id"] for o in self._houses if o["label"] == old)
        properties.change(properties.shown(entry), properties.shown(entry) | {"name": new}, option)
        self._sync()

    def release(self, version: str = "", answers: bool = True, genuine: bool = True) -> None:
        """What the maker of the program has announced. Without a version there is nothing new."""

        def look(where):
            if not answers:
                raise httpx.ConnectError("off")
            if version == "falsch":
                raise RuntimeError(update.NOT_OURS)
            return update.Release(version, "", 1, "", "https://beispiel.test/neu") if version else None

        update.look, self.page.updates.source = look, {"address": "", "key": ""}
        (settings.load().data_dir / "echt").unlink(missing_ok=True)
        if genuine:
            (settings.load().data_dir / "echt").touch()

    def down(self, off: bool = True) -> None:
        self._down = off

    def listed(self) -> dict:
        """The file with the properties, as the next program reads it."""
        return properties.read(properties.file())

    def opened(self) -> list[str]:
        return self._opened

    def sums(self, year: int = 2025) -> dict:
        """What the page has to show, from the function that fills it."""
        return startpage.desk.numbers(self, settings.load(), year)

    # what the tasks do

    def _sync(self) -> None:
        """`objekt abgleichen`"""

        def count(option: str) -> int:
            return sum(self._value(d, model.OBJEKT) == option for d in self.documents)

        before = {o["id"]: o["label"] for o in self._houses}
        self._houses = [
            {"id": f"neu{time.time_ns()}"} | option
            for option in provision.merge_options(self._houses, model.properties().remembered, count)
        ]
        for option in self._houses:
            for row in self.documents:
                if self._value(row, model.OBJEKT) == option["id"] and before.get(option["id"]) != option["label"]:
                    row["modified"] = now()  # its file gets another path
        self.refresh()

    def _again(self) -> None:
        """`pruefen --nochmal`, as far as it is about the house"""
        for row in self.documents:
            open_ = self._value(row, model.STATUS) == f"opt{model.STATES.index(model.PRUEFEN)}"
            if open_ and not self._value(row, model.OBJEKT):
                known, gross = model.properties(), self._value(row, model.BRUTTO)[3:]
                category = OPTIONS[model.KATEGORIE][int(self._value(row, model.KATEGORIE)[3:])]
                found = checks.find_properties(row["content"], known)
                rental = model.categories()[category].rental
                if len(found) == 1 and rental:
                    self.judge(row["id"], place=found[0], gross=gross)
                elif len(found) == 1:
                    wrong = " ".join(checks._property_reasons(model.categories()[category], None, found))
                    self.judge(row["id"], model.PRUEFEN, category, found[0], gross, reason=wrong)
                elif not rental and not suggest.missing_house(row["content"], known):
                    self.judge(row["id"], place=None, gross=gross, category=category)

    @staticmethod
    def _value(row: dict, name: str):
        return next((c["value"] for c in row["custom_fields"] if c["field"] == FIELD_IDS[name]), None)

    # answers

    def _row(self, number: int) -> dict:
        return next(d for d in self.documents if d["id"] == number)

    def _made(self) -> dict[str, dict]:
        choices = {n: [{"id": f"opt{i}", "label": x} for i, x in enumerate(labels)] for n, labels in OPTIONS.items()}
        choices[model.OBJEKT] = self._houses
        return {
            name: {"id": FIELD_IDS[name], "name": name, "data_type": kind,
                   "extra_data": {"select_options": choices.get(name, [])}}
            for name, kind in model.FIELDS.items()
        }  # fmt: skip

    def _answer(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            if self._down:
                raise httpx.ConnectError("off")
            return self._found(request, dict(request.url.params))

    def _found(self, request: httpx.Request, query: dict) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")[1:]
        if parts[1:] == ["post_document"]:
            name = re.search(rb'filename="(.*?)"', request.content)[1].decode()
            self.task(name, "pending", folder=False)
            return httpx.Response(200, json=self._tasks[-1]["task_id"])
        if parts[0] == "documents" and len(parts) > 1:
            row = self._row(int(parts[1]))
            if len(parts) > 2:
                return httpx.Response(200, content=PICTURE, headers={"content-type": "image/png"})
            if request.method == "PATCH":
                row |= json.loads(request.content) | {"modified": now()}
            return httpx.Response(200, json=row)
        if parts[0] == "mail_accounts" and request.method == "DELETE":
            self._boxes = [box for box in self._boxes if box["id"] != int(parts[1])]
            return httpx.Response(204)
        if parts[0] == "tasks":
            rows = self._tasks[::-1]
            if "ordering" not in query or "is_complete" in query:
                rows = [t for t in rows if bool(t["date_done"]) == ("is_complete" in query)]
            return httpx.Response(200, json={"results": rows, "next": None})
        rows = {
            "custom_fields": lambda: list(self._made().values()),
            "tags": lambda: [{"id": READ, "name": model.TAG_READ}, {"id": EXCEL, "name": model.TAG_EXCEL}],
            "mail_accounts": lambda: self._boxes,
            "correspondents": lambda: [{"id": i, "name": n} for i, n in enumerate(self.senders, 1)],
            "document_types": lambda: [{"id": i, "name": n} for i, n in enumerate(model.DOCUMENT_TYPES, 1)],
            "documents": lambda: [d for d in self.documents if self._fits(d, query)],
        }[parts[0]]()  # fmt: skip
        page, size = int(query.get("page", 1)), int(query.get("page_size", 25))
        more = "next" if len(rows) > page * size else None
        return httpx.Response(
            200, json={"count": len(rows), "results": rows[(page - 1) * size : page * size], "next": more}
        )

    @staticmethod
    def _fits(row: dict, query: dict) -> bool:
        status = World._value(row, model.STATUS)
        wanted = {int(x) for x in query.get("tags__id__all", "").split(",") if x}
        unwanted = {int(x) for x in query.get("tags__id__none", "").split(",") if x}
        numbers = {int(x) for x in query.get("id__in", "").split(",") if x}
        if not wanted <= set(row["tags"]) or unwanted & set(row["tags"]) or (numbers and row["id"] not in numbers):
            return False
        for name in ("modified", "added"):
            if (after := query.get(f"{name}__gt")) and datetime.fromisoformat(row[name]) <= datetime.fromisoformat(
                after
            ):
                return False
        match json.loads(query.get("custom_field_query", "null")):
            case None:
                return True
            case ["OR", _]:
                return status is None
            case [model.STATUS, "isnull", False]:
                return status is not None
            case [name, "exact", option]:
                return World._value(row, name) == option
        raise AssertionError(query)


class Tasks(jobs.Jobs):
    """The tasks themselves are the stand-in above. What they change in the archive happens here, after them."""

    def __init__(self, world: World) -> None:
        super().__init__((sys.executable, __file__, "--aufgabe"))
        self.world = world

    def _call(self, job, step) -> bool:
        done = super()._call(job, step)
        if step == ("objekt", "abgleichen"):
            self.world._sync()
        elif step == ("pruefen", "--nochmal"):
            self.world._again()
        return done


PICTURE = b""


def main() -> None:
    from io import BytesIO

    from PIL import Image

    global PICTURE
    memory = BytesIO()
    Image.new("RGB", (420, 594), "white").save(memory, "PNG")
    PICTURE = memory.getvalue()

    folders = {"ARCHIVE_DIR": "archiv", "INBOX_DIR": "eingang", "REPORT_DIR": "berichte", "BACKUP_DIR": "sicherung",
               "DATA_DIR": "data", "CONFIG_DIR": "config"}  # fmt: skip
    for name in folders.values():
        (HOME / name).mkdir()
    shutil.copy(settings.ROOT / "config" / "kategorien.yaml", HOME / "config")
    settings.save(
        {key: str(HOME / name) for key, name in folders.items()}
        | {"START_KEY": KEY, "PORT_START": str(free_port()), "PORT_ARCHIV": "1", "PORT_CHAT": "1", "APP_NAME": NAME}
        | {"WORKER_TOKEN": "t"}
    )
    properties.write(HOME / "config" / "objekte.yaml", {"objekte": [{"name": n} for n in OPTIONS[model.OBJEKT]]})

    world = World()
    startpage.LOOK = 0
    startpage.Paperless = lambda *args: world.refresh() or world  # the page makes a new client for each question
    startpage.reader.of = lambda s: type("Reader", (), {"status": lambda self: world._reader})()
    startpage.provision.admin = lambda s, **more: world
    startpage.allow_in_front = lambda: None
    arrived = doctor.arrived
    doctor.arrived = lambda path: arrived(path) - world._ages.get(path.name, 0)
    startpage.os.startfile = lambda path, **more: world._opened.append(Path(path).name)
    doctor.lines = lambda s: iter([doctor.Line(True, "Alles gut.", "ordner")])

    page = startpage.Page(settings.load())
    page.jobs = Tasks(world)
    world.page = page
    server = startpage.Server(page)
    threading.Thread(target=server.serve_forever, args=[0.02], daemon=True).start()
    print(json.dumps(startpage.address_with_key(settings.load())), flush=True)
    sys.stdin.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        command = json.loads(line)
        result = getattr(world, command.pop("do"))(**command)
        print(json.dumps({"result": result, "errors": list(page.errors)}), flush=True)
    server.shutdown()
    shutil.rmtree(HOME, ignore_errors=True)


if __name__ == "__main__":
    main()
