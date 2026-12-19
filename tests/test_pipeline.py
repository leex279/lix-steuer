"""Which document is at which station, one test per situation, and the questions behind it against a made-up archive."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from test_desk import two_years
from test_report import config  # noqa: F401  (config is a fixture)

from steuer import desk, model, pipeline, records, worker
from steuer.paperless import Paperless, PaperlessError
from steuer.pipeline import BROKEN, Document, File, Task
from steuer.reader import State
from steuer.settings import Settings

NOW = datetime(2026, 12, 19, 10, 0).astimezone()
READY = State(None, None, None)
HOUSE = "Lindenstraße 12"


def ago(**time) -> datetime:
    return NOW - timedelta(**time)


def record(status=model.AUTO, category="Vermietung Instandhaltung", kind=model.RECHNUNG, **more) -> records.Record:
    values = dict(
        id=7, year=2025, category=category, property=HOUSE, direction=model.categories()[category].direction,
        sender="Elektro Beispiel GmbH", title="Klingel", date=date(2025, 3, 14), number="1", gross=Decimal("386.75"),
        net=None, vat=None, status=status, document_type=kind, link="",
    )  # fmt: skip
    return records.Record(**values | more)


def look(files=(), tasks=(), documents=(), waiting=None, reader=READY) -> dict:
    if waiting is None:
        waiting = sum(d.tagged and d.record is None for d in documents)
    return pipeline.stations(list(files), list(tasks), list(documents), waiting, reader, NOW)


def one(**given) -> dict:
    (item,) = look(**given)["items"]
    return item


def short(item: dict) -> tuple:
    return item["station"], item["state"], item["text"], item["action"]


def task(status="started", name="a.pdf", **more) -> Task:
    times = {"started": ago(seconds=20)} if status == "started" else {}
    times |= {"done": ago(minutes=1)} if status in ("success", "failure") else {}
    return Task(**{"name": name, "status": status, "created": ago(minutes=2)} | times | more)


def file(name="a.pdf", size=5, **age) -> File:
    return File(name, size, ago(**age or {"seconds": 5}))


def document(**more) -> Document:
    return Document(**{"id": 7, "name": "a.pdf", "changed": ago(seconds=30)} | more)


# one test per row of the table ---------------------------------------------------

EINGANG = [
    (file(), "wait", "liegt im Eingang und wird gleich übernommen", None),
    (file("a.zip"), "stuck", "Bitte erst entpacken und die Dateien einzeln ablegen.", "eingang"),
    (file("a.MSG"), "stuck", "Bitte die E-Mail öffnen und den Anhang hier ablegen.", "eingang"),
    (file("a.exe"), "stuck", "Diese Art von Datei nimmt das Archiv nicht an.", "eingang"),
    (file(size=0), "wait", "liegt im Eingang und wird gleich übernommen", None),
    (file(size=0, minutes=2), "stuck", "Die Datei ist leer.", "eingang"),
    (file(minutes=2), "wait", "liegt noch im Eingang, das Archiv holt sie in höchstens fünf Minuten", None),
    (file(minutes=11), "stuck", "Das Archiv hat diese Datei noch nicht geholt.", "neustart"),
]


@pytest.mark.parametrize(("given", "state", "text", "action"), EINGANG)
def test_file_in_the_folder(given, state, text, action):
    assert short(one(files=[given])) == ("eingang", state, text, action)


ARCHIV = [
    (task(), False, ("archiv", "work", "Text wird erkannt", None)),
    (task(started=ago(minutes=5)), False, ("archiv", "work", "Text wird erkannt, seit 5 Minuten", None)),
    (task("pending"), False, ("archiv", "wait", "wartet im Archiv", None)),
    (task("pending", created=ago(minutes=11)), False,
     ("archiv", "stuck", "Das Archiv kommt gerade nicht voran.", "neustart")),
    (task("failure", from_folder=True), True, ("archiv", "stuck", BROKEN, "eingang")),
    (task("failure"), False, ("archiv", "stuck", BROKEN, "schliessen")),
    (task("failure", duplicate=True), False, ("fertig", "done", "war schon im Archiv", None)),
    (task("failure", duplicate=True, in_trash=True), False,
     ("fertig", "done", "liegt im Papierkorb des Archivs und bleibt dort", None)),
    (task("success", document=7, done=NOW), False, ("ki", "wait", "wartet auf die KI", None)),
]  # fmt: skip


@pytest.mark.parametrize(("given", "has_file", "expected"), ARCHIV)
def test_task_of_the_archive(given, has_file, expected):
    files = [file(minutes=3)] if has_file else []
    assert short(one(files=files, tasks=[given])) == expected


def test_a_waiting_task_is_not_stuck_while_the_archive_works_on_another():
    items = look(tasks=[task("pending", created=ago(minutes=30)), task(name="b.pdf")])["items"]
    assert {item["state"] for item in items} == {"wait", "work"}


@pytest.mark.parametrize(
    "gone",
    [
        task("success", document=7),  # its document has long gone its way
        task("failure", from_folder=True),  # the person has taken the file away
        task("failure", duplicate=True, done=ago(minutes=11)),
        task("failure", done=ago(hours=25)),
        task("revoked"),
    ],
)
def test_task_that_is_over_is_not_shown(gone):
    assert look(tasks=[gone])["items"] == []


PAUSED = State(None, None, NOW + timedelta(minutes=2))
TAGGED = document(tagged=True)
DOCUMENTS = [
    (TAGGED, State(7, ago(seconds=30), None), ("ki", "work", "wird von der KI gelesen", None)),
    (TAGGED, State(7, ago(minutes=3), None), ("ki", "work", "wird von der KI gelesen, seit 3 Minuten", None)),
    (TAGGED, State(5, ago(seconds=30), None), ("ki", "wait", "wartet auf die KI", None)),
    (TAGGED, None, ("ki", "stuck", "Der Belegleser antwortet nicht.", "neustart")),
    (TAGGED, PAUSED,
     ("ki", "stuck", "Das Sprachmodell antwortet nicht. Nächster Versuch um 10:02 Uhr.", "neustart")),
    (document(), None, ("pruefung", "work", "wird geprüft", None)),
    (document(changed=ago(minutes=11)), None, ("pruefung", "stuck", "Die Prüfung kommt nicht voran.", "neustart")),
    (document(table=True), None, ("fertig", "done", "liegt im Archiv", None)),
    (document(table=True, tagged=True), None, ("fertig", "done", "liegt im Archiv", None)),
    (document(record=record()), None, ("fertig", "done", f"zählt mit bei {HOUSE}", None)),
    (document(record=record(model.HAND, "Spenden")), None, ("fertig", "done", "zählt mit bei Spenden", None)),
    (document(record=record(property=None)), None,
     ("fertig", "done", "zählt mit bei Vermietung Instandhaltung", None)),
    (document(record=record(model.PRUEFEN)), None, ("fertig", "done", "braucht Ihren Blick", "beleg")),
    (document(record=record(model.ABGELEGT, kind="Sonstiges")), None,
     ("fertig", "done", "ist abgelegt, keine Rechnung", None)),
    (document(record=record(model.ABGELEGT)), None, ("fertig", "done", "ist abgelegt", None)),
    (document(record=record(), tagged=True), READY, ("fertig", "done", f"zählt mit bei {HOUSE}", None)),
]  # fmt: skip


@pytest.mark.parametrize(("given", "reader", "expected"), DOCUMENTS)
def test_document(given, reader, expected):
    assert short(one(documents=[given], reader=reader)) == expected


def test_finished_documents_leave_after_ten_minutes():
    old = ago(minutes=11)
    assert (
        look(documents=[document(record=record(), changed=old), document(id=8, table=True, changed=old)])["items"] == []
    )


def test_the_queue_says_how_many_come_first():
    documents = [document(id=n, name=f"{n}.pdf", tagged=True) for n in (3, 1, 2)]
    texts = {i["name"]: i["text"] for i in look(documents=documents, reader=State(1, NOW, None))["items"]}
    assert texts == {"1.pdf": "wird von der KI gelesen", "2.pdf": "wartet auf die KI, ein Beleg ist davor",
                     "3.pdf": "wartet auf die KI, 2 Belege sind davor"}  # fmt: skip


def test_name_is_the_file_until_it_was_read_and_then_the_sender():
    read = {"sender": "Elektro Beispiel GmbH"}
    assert one(documents=[document(tagged=True, **read)])["name"] == "a.pdf"
    assert one(documents=[document(**read)])["name"] == "Elektro Beispiel GmbH"
    assert one(documents=[document(record=record(model.PRUEFEN, sender=""))])["name"] == "a.pdf"


# what belongs together -----------------------------------------------------------


def test_a_document_that_is_file_task_and_document_at_once_is_one_item():
    given = dict(files=[file(minutes=1)], tasks=[task("success", document=7, done=NOW, from_folder=True)])
    assert one(**given, documents=[document(tagged=True)])["station"] == "ki"
    assert one(**given)["station"] == "ki"


def test_the_sheet_keeps_its_key_from_the_folder_to_the_end():
    steps = [
        dict(files=[file()]),
        dict(files=[file()], tasks=[task("pending", from_folder=True)]),
        dict(files=[file()], tasks=[task(from_folder=True)]),
        dict(tasks=[task("success", document=7)], documents=[document(tagged=True)]),
        dict(tasks=[task("success", document=7)], documents=[document()]),
        dict(tasks=[task("success", document=7)], documents=[document(record=record())]),
    ]
    seen = [one(**step) for step in steps]
    assert [item["station"] for item in seen] == ["eingang", "archiv", "archiv", "ki", "pruefung", "fertig"]
    assert len({item["key"] for item in seen}) == 1


def test_two_files_of_the_same_name_are_two_items():
    items = look(files=[file("Scan.pdf"), file("Scan.pdf")])["items"]
    assert len({item["key"] for item in items}) == 2
    items = look(files=[file("Scan.pdf"), file("Scan.pdf")], tasks=[task(name="Scan.pdf", from_folder=True)])["items"]
    assert sorted(item["station"] for item in items) == ["archiv", "eingang"]


def test_a_new_scan_takes_over_nothing_from_the_one_of_yesterday():
    done = {"created": ago(hours=20), "done": ago(hours=20), "from_folder": True, "name": "Scan.pdf"}
    for old in (task("failure", **done), task("success", document=3, **done), task("failure", duplicate=True, **done)):
        item = one(files=[file("Scan.pdf")], tasks=[old])
        assert (item["station"], item["state"], item["key"]) == ("eingang", "wait", "Scan.pdf#2")


def test_a_damaged_file_that_was_tried_twice_is_one_item():
    tries = [task("failure", from_folder=True, created=ago(minutes=m), done=ago(minutes=m)) for m in (9, 1)]
    assert short(one(files=[file(minutes=12)], tasks=tries)) == ("archiv", "stuck", BROKEN, "eingang")


def test_document_with_tag_and_state_is_only_finished():
    answer = look(documents=[document(tagged=True, record=record(model.PRUEFEN))])
    assert [i["station"] for i in answer["items"]] == ["fertig"] and answer["stations"]["ki"] == 0


# numbers and reasons -------------------------------------------------------------


def test_a_long_queue_gives_one_reason_complete_numbers_and_few_items():
    documents = [document(id=n, name=f"{n}.pdf", tagged=True) for n in range(1, 101)]
    finished = document(id=500, record=record())
    answer = look(documents=[*documents, finished], waiting=200, reader=PAUSED)
    ((reason),) = answer["stuck"]
    assert (reason["name"], reason["count"], reason["station"], reason["action"]) == ("1.pdf", 200, "ki", "neustart")
    assert answer["stations"] == {"eingang": 0, "archiv": 0, "ki": 200, "pruefung": 0, "fertig": 1}
    assert len(answer["items"]) == 60 and answer["items"][0]["text"].startswith("zählt mit")


def test_every_reason_is_among_the_items():
    files = [file(f"{n}.pdf") for n in range(80)] + [file("a.zip"), file("b.zip"), file("c.eml")]
    broken = [task("failure", name="x.pdf", id="t1"), task("failure", name="y.pdf", id="t2")]
    answer = look(files=files, tasks=[*broken, task(name="z.pdf")])
    assert [(r["name"], r["count"]) for r in answer["stuck"]] == [("x.pdf", 2), ("a.zip", 2), ("c.eml", 1)]
    assert {"x.pdf", "a.zip", "c.eml", "z.pdf"} <= {item["name"] for item in answer["items"]}
    assert len(answer["items"]) == 60 and answer["stations"]["eingang"] == 83
    closable = {r["action"]: r.get("items") for r in answer["stuck"]}
    assert closable == {"schliessen": [["t1", "x.pdf"], ["t2", "y.pdf"]], "eingang": None}


def test_a_long_queue_hides_no_other_station():
    documents = [document(id=n, name=f"{n}.pdf", tagged=True) for n in range(1, 101)]
    items = look(files=[file(f"foto-{n}.jpg") for n in range(9)], documents=documents, tasks=[task("pending")])["items"]
    count = {s: sum(i["station"] == s for i in items) for s in ("eingang", "archiv", "ki")}
    assert count == {"eingang": 8, "archiv": 1, "ki": 51}


def test_the_newest_five_finished_come_first():
    documents = [document(id=n, changed=ago(minutes=n), record=record(sender=f"Firma {n}")) for n in range(1, 9)]
    for d in documents:
        object.__setattr__(d, "sender", d.record.sender)
    assert [i["name"] for i in look(documents=documents)["items"][:5]] == [f"Firma {n}" for n in range(1, 6)]


# what counts where ----------------------------------------------------------------


def test_finished_documents_name_the_place_where_the_numbers_count_them(config):  # noqa: F811
    """The page lets a sheet fly there and shows its amount, so both must be those of the table."""
    p = two_years()
    p.add("2025-05-01", "Hausdienst", "ohne Objekt", Steuerkategorie="Vermietung Instandhaltung", Brutto="50.15",
          Steuerjahr=2025, Prüfstatus=model.HAND)  # fmt: skip
    places: dict[tuple, Decimal] = {}
    for r in records.read(p, config):
        item = one(documents=[document(id=r.id, record=r)])
        goes = item["goes"]
        if r.status == model.PRUEFEN:
            assert (goes, item["action"], item["amount"]) == ({"document": r.id}, "beleg", None)
        elif not r.counted or r.direction == "neutral":
            assert goes == {} and item["amount"] is None
        else:
            place = goes["property"], goes["category"], goes["year"]
            places[place] = places.get(place, Decimal(0)) + Decimal(item["amount"] or 0)
    rental = {c.name for c in model.categories().values() if c.rental}
    for year in (2024, 2025):
        shown = desk.numbers(p, config, year)
        cells = {(row["property"], name): a for row in shown["properties"] for name, a in row["amounts"].items()}
        cells |= {(x["name"], "Vermietung Anschaffung"): x["amount"] for x in shown["purchase"]}
        cells |= {(None, x["name"]): x["amount"] for x in shown["outside"]}
        mine = {(house, category): a for (house, category, y), a in places.items() if y == year}
        assert mine and all(Decimal(cells[place]) == amount for place, amount in mine.items())
        assert {place for place, amount in cells.items() if Decimal(amount)} <= set(mine)
    assert any(house is None and category in rental for house, category, _ in places)


# the questions -------------------------------------------------------------------

SECRET = "geheim Kontoauszug Musterbank"
READ, EXCEL = 1, 2


class Archive(Paperless):
    """Answers what `pipeline.look` asks, with raw rows as Paperless has them."""

    def __init__(self):
        self.documents, self.tasks, self.down = [], [], None
        self.__dict__["fields"] = {
            name: {"id": i, "data_type": kind, "extra_data": {"select_options": self._options(name)}}
            for i, (name, kind) in enumerate(model.FIELDS.items(), 1)
        }

    @staticmethod
    def _options(name):
        labels = {model.KATEGORIE: model.categories(), model.OBJEKT: [HOUSE], model.STATUS: model.STATES}
        return [{"id": f"id {x}", "label": x} for x in labels.get(name, ())]

    def add(self, number, tags=(), **values):
        fields = {n: f for n, f in self.fields.items()}
        stored = [
            {"field": fields[n]["id"], "value": f"id {v}" if model.FIELDS[n] == "select" else v}
            for n, v in values.items()
        ]
        now = datetime.now().astimezone().isoformat()
        self.documents.append(
            {"id": number, "title": f"Titel {number}", "created": "2025-03-14", "added": now, "modified": now,
             "correspondent": 4, "document_type": 1, "custom_fields": stored, "tags": list(tags),
             "original_file_name": f"{number}.pdf"}
        )  # fmt: skip

    def task(self, name, status, **result):
        now = datetime.now().astimezone().isoformat()
        self.tasks.append(
            {"task_id": f"t{len(self.tasks)}", "task_type": "consume_file", "trigger_source": "api_upload",
             "status": status, "date_created": now, "date_started": now, "date_done": now if result else None,
             "input_data": {"filename": name, "mime_type": "application/pdf"}, "result_data": result or None}
        )  # fmt: skip

    def get(self, path, **params):
        if self.down:
            raise self.down
        if path == "tasks/":
            params = {"ordering": ""} | params
            assert params["task_type"] == "consume_file"
            if params["ordering"] == "-date_created":
                return {"results": self.tasks[::-1][: params["page_size"]]}
            done = "is_complete" in params
            return {"results": [t for t in self.tasks if bool(t["date_done"]) == done]}
        assert path == "documents/" and "content" not in params["fields"]
        if params["ordering"] == "-modified":
            newest = sorted(self.documents, key=lambda d: d["modified"], reverse=True)[: params["page_size"]]
            return {"count": len(self.documents), "results": [{k: d[k] for k in ("id", "modified")} for d in newest]}
        wanted, unwanted = params.get("tags__id__all"), params.get("tags__id__none", "")
        query = json.loads(params["custom_field_query"]) if "custom_field_query" in params else None
        status = self.fields[model.STATUS]["id"]
        rows = [
            d
            for d in self.documents
            if (wanted is None or wanted in d["tags"])
            and not {int(x) for x in unwanted.split(",") if x} & set(d["tags"])
            and (query is None or any(c["field"] == status for c in d["custom_fields"]) == (query[0] != "OR"))
        ]
        return {"count": len(rows), "results": rows[: params["page_size"]]}

    def all(self, path, page_size=100, **params):
        names = {"tags/": {READ: model.TAG_READ, EXCEL: model.TAG_EXCEL}, "correspondents/": {4: "Firma Beispiel"},
                 "document_types/": {1: model.RECHNUNG}}[path]  # fmt: skip
        assert path != "correspondents/" or params["id__in"] == "4"
        return iter([{"id": i, "name": name} for i, name in names.items()])


class Reading:
    def __init__(self, state):
        self.state = state

    def status(self):
        return self.state


@pytest.fixture
def inbox(tmp_path):
    (tmp_path / "unter").mkdir()
    return tmp_path


def ask(archive, inbox, state=READY):
    return pipeline.look(archive, Reading(state), Settings({"INBOX_DIR": str(inbox), "PORT_ARCHIV": "1"}), set())


def test_look_finds_everything_once(inbox):
    archive = Archive()
    for name in ("neu.pdf", "unter/auch.jpg", "~$offen.xlsx", "laden.crdownload", "desktop.ini", "halb.tmp"):
        (inbox / name).write_bytes(b"x")
    archive.add(1, [READ])
    archive.add(2)
    archive.add(3, **{model.STATUS: model.AUTO, model.KATEGORIE: "Spenden", model.BRUTTO: "EUR20.00", model.JAHR: 2025})
    archive.add(4, [EXCEL])
    archive.task("5.pdf", "started")
    archive.task("1.pdf", "success", document_id=1)
    archive.task("kaputt.pdf", "failure", error_message=SECRET, traceback=SECRET)
    answer = ask(archive, inbox)
    assert answer["archive"] is True
    assert {(i["name"], i["station"]) for i in answer["items"]} == {
        ("neu.pdf", "eingang"), ("auch.jpg", "eingang"), ("5.pdf", "archiv"), ("kaputt.pdf", "archiv"), ("1.pdf", "ki"),
        ("Firma Beispiel", "pruefung"), ("Firma Beispiel", "fertig"),
    }  # fmt: skip
    assert len(answer["items"]) == 8 and answer["stations"]["fertig"] == 2
    assert not any(word in json.dumps(answer) for word in SECRET.split())
    assert "when" not in answer["items"][0]


def test_a_file_that_the_archive_has_overlooked_is_touched_once(inbox, monkeypatch):
    archive, woken, real = Archive(), set(), pipeline.datetime
    settings = Settings({"INBOX_DIR": str(inbox), "PORT_ARCHIV": "1"})
    names = ("a.pdf", "unter/b.pdf", "in-arbeit.pdf", "c.zip", "leer.pdf")
    for name in names:
        (inbox / name).write_bytes(b"" if name == "leer.pdf" else b"x")
    archive.task("in-arbeit.pdf", "started")
    archive.tasks[0]["trigger_source"] = "folder_consume"
    before = {name: (inbox / name).stat().st_mtime for name in names}

    def moved(**later) -> dict[str, int]:
        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return real.now(tz) + timedelta(**later)

        monkeypatch.setattr(pipeline, "datetime", Clock)
        pipeline.look(archive, Reading(READY), settings, woken)
        found = {
            name: round((inbox / name).stat().st_mtime - before[name]) for name in names if (inbox / name).exists()
        }
        return {name: seconds for name, seconds in found.items() if seconds}

    assert moved(seconds=10) == {}, "the archive still waits whether it changes"
    assert moved(seconds=40) == {"a.pdf": 2, "unter/b.pdf": 2}
    assert moved(seconds=45) == {"a.pdf": 2, "unter/b.pdf": 2}, "every change would let the archive wait again"
    assert (inbox / "a.pdf").read_bytes() == b"x"

    (inbox / "a.pdf").unlink()
    moved(seconds=50)
    (inbox / "a.pdf").write_bytes(b"neu")  # tomorrow's scan has the same name
    before["a.pdf"] = (inbox / "a.pdf").stat().st_mtime
    assert moved(seconds=55)["a.pdf"] == 2


def test_look_counts_the_whole_queue(inbox):
    archive = Archive()
    for number in range(1, 151):
        archive.add(number, [READ])
    answer = ask(archive, inbox, None)
    assert answer["stations"]["ki"] == 150 and answer["stuck"][0]["count"] == 150


@pytest.mark.parametrize("error", [httpx.ConnectError(SECRET), PaperlessError(502, "GET", "documents/", SECRET)])
def test_without_the_archive_the_files_are_still_there(inbox, error):
    archive = Archive()
    archive.down = error
    for name in ("neu.pdf", "a.zip"):
        (inbox / name).write_bytes(b"x")
    answer = ask(archive, inbox)
    assert answer["archive"] is False
    assert {(i["name"], i["state"], i["action"]) for i in answer["items"]} == {
        ("neu.pdf", "stuck", "neustart"), ("a.zip", "stuck", "eingang"),
    }  # fmt: skip
    assert "Das Archiv antwortet nicht." in [r["text"] for r in answer["stuck"]]


def test_everything_that_puts_something_on_its_way_changes_the_mark(inbox):
    archive, seen = Archive(), []

    def mark():
        return pipeline.mark(archive, Settings({"INBOX_DIR": str(inbox)}))

    def drop():
        (inbox / "neu.pdf").write_bytes(b"x")

    def edit():
        archive.documents[0]["modified"] = datetime.now().astimezone().isoformat()

    def down():
        archive.down = httpx.ConnectError(SECRET)

    steps = (
        drop,
        lambda: archive.task("a.pdf", "started"),
        lambda: archive.task("b.pdf", "failure", error_message="x"),
        lambda: archive.add(1, [READ]),
        edit,
        archive.documents.clear,
        down,
    )
    for step in steps:
        before = mark()
        assert mark() == before, "nothing has happened"
        step()
        seen.append(mark())
        assert seen[-1] != before
    assert seen[-1] is None, "an archive that does not answer is looked at in full"


def test_an_error_of_this_program_is_not_called_an_archive_that_does_not_answer(inbox):
    archive = Archive()
    archive.down = PaperlessError(400, "GET", "documents/")
    with pytest.raises(PaperlessError):
        ask(archive, inbox)


def test_worker_and_page_mean_the_same_documents():
    """Both ask with the filters of the worker, otherwise one would show what the other does not judge."""
    assert json.loads(worker.no_state())[0] == "OR" and worker.is_table({"original_file_name": "a.XLSX"})
