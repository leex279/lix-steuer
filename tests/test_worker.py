"""What the worker does, against an archive in memory. For the real filters see integration/test_import.py."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from steuer import model, worker
from steuer.model import ABGELEGT, AUTO, GUTSCHRIFT, HAND, PRUEFEN, RECHNUNG
from steuer.paperless import Paperless, PaperlessError
from steuer.settings import Settings

READ, EXCEL = 1, 2
TYPES = {i: name for i, name in enumerate(model.DOCUMENT_TYPES, 1)}
FIELD_IDS = {name: i for i, name in enumerate(model.FIELDS, 1)}
FIELD_NAMES = {
    "kategorie": model.KATEGORIE,
    "objekt": model.OBJEKT,
    "jahr": model.JAHR,
    "brutto": model.BRUTTO,
    "nummer": model.NUMMER,
    "status": model.STATUS,
}
HOUSE = model.Property("Lindenstraße 12", ("Lindenstraße 12",), "12345 Musterstadt", ())
NOW = datetime.now().astimezone()
TEXT = "Rechnung 2025-1 vom 14.03.2025\nObjekt Lindenstraße 12\nGesamtbetrag 119,00 €"


class Archive(Paperless):
    """Keeps documents in a dict and understands the filters the worker uses."""

    def __init__(self):
        self.documents: dict[int, dict] = {}
        self.patches: list[tuple[int, dict]] = []
        self.broken: set[int] = set()
        self.__dict__["fields"] = {
            name: {"id": i, "data_type": model.FIELDS[name], "extra_data": {"select_options": self._options(name)}}
            for name, i in FIELD_IDS.items()
        }

    @staticmethod
    def _options(name: str) -> list[dict]:
        labels = {model.KATEGORIE: model.categories(), model.OBJEKT: [HOUSE.name], model.STATUS: model.STATES}
        return [{"id": f"id {label}", "label": label} for label in labels.get(name, ())]

    def refresh(self):
        pass

    def add(self, text=TEXT, kind=RECHNUNG, sender=1, tags=(), name="a.pdf", created="2025-03-14", hours=0, **values):
        number = len(self.documents) + 1
        self.documents[number] = {
            "id": number,
            "content": text,
            "document_type": {v: k for k, v in TYPES.items()}.get(kind),
            "correspondent": sender,
            "tags": list(tags),
            "original_file_name": name,
            "created": created,
            "added": (NOW - timedelta(hours=hours)).isoformat(),
            "notes": [],
            "custom_fields": [],
        }
        if values:
            self.set_values(number, {FIELD_NAMES[k]: v for k, v in values.items()})
        self.patches.clear()
        return number

    def read(self, **changes):
        """An invoice as the reader leaves it behind."""
        values = {"kategorie": "Vermietung Instandhaltung", "brutto": Decimal("119.00"), "nummer": "2025-1"}
        return self.add(**{"hours": 5, **values, **changes})

    def get(self, path, **params):
        return json.loads(json.dumps(self.documents[int(path.split("/")[1])]))

    def all(self, path, **params):
        if path == "document_types/":
            return iter([{"id": i, "name": name} for i, name in TYPES.items()])
        query = json.loads(params.get("custom_field_query", "null"))
        wanted, unwanted = params.get("tags__id__all"), params.get("tags__id__none", "")
        return iter(
            [
                self.get(f"documents/{i}/")
                for i, d in sorted(self.documents.items())
                if (wanted is None or wanted in d["tags"])
                and not {int(t) for t in unwanted.split(",") if t} & set(d["tags"])
                and (query is None or self._matches(d, query))
            ]
        )

    def _matches(self, document, query):
        if query[0] == "OR":
            return any(self._matches(document, q) for q in query[1])
        stored = {c["field"]: c["value"] for c in document["custom_fields"]}
        name, operator, value = query
        field = FIELD_IDS[name]
        if operator == "in":
            return stored.get(field) in [f"EUR{v}" for v in value]
        return {
            "exists": (field in stored) == value,
            "isnull": field in stored and (stored[field] is None) == value,
            "exact": stored.get(field) == value,
        }[operator]

    def by_name(self, path):
        return {model.TAG_READ: {"id": READ}, model.TAG_EXCEL: {"id": EXCEL}}

    def patch(self, path, data):
        number = int(path.split("/")[1])
        if number in self.broken:
            raise PaperlessError(500, "PATCH", path, "geheimer Text")
        self.patches.append((number, data))
        self.documents[number] |= data
        return self.documents[number]

    def post(self, path, data):
        self.documents[int(path.split("/")[1])]["notes"].append(data)

    def value(self, number, name):
        return self.values(self.documents[number])[name]

    def state(self, number):
        return self.value(number, model.STATUS)

    def notes(self, number):
        return [note["note"] for note in self.documents[number]["notes"]]


@pytest.fixture
def archive(monkeypatch):
    monkeypatch.setattr(model, "properties", lambda: model.Properties((), (HOUSE,)))
    worker.STOP.clear()
    return Archive()


@pytest.fixture
def settings(tmp_path):
    return Settings({"DATA_DIR": str(tmp_path), "WORKER_SECONDS": "900", "PORT_ARCHIV": "1"})


@pytest.fixture
def others(monkeypatch):
    """The steps other modules do."""
    steps = SimpleNamespace(
        sync_workbooks=lambda *_: {"neu": 1}, write_reports=lambda *_: [2025], sync_rows=lambda *_: None
    )
    monkeypatch.setattr(worker, "_module", lambda name: steps)
    return steps


def rounds(archive, settings, hours=0.0, state=None):
    """Judge once, or every 15 minutes over some hours."""
    state = state or worker._load(settings)
    for _ in range(int(hours * 4) + 1):
        worker.judge_documents(archive, settings, state)
        state["zeit"] = (datetime.fromisoformat(state["zeit"]) - timedelta(minutes=15)).isoformat()
    return state


def test_read_invoice_gets_state_year_and_property_in_one_request(archive, settings):
    number = archive.read()
    rounds(archive, settings)
    values = archive.values(archive.documents[number])
    assert (values[model.STATUS], values[model.JAHR], values[model.OBJEKT]) == (AUTO, 2025, HOUSE.name)
    assert values[model.BRUTTO] == Decimal("119.00")
    assert len(archive.patches) == 1 and archive.notes(number) == []


def test_reasons_are_written_once_even_if_the_state_could_not_be_saved(archive, settings):
    number = archive.read(brutto=Decimal("19.00"))
    archive.broken.add(number)
    assert worker.judge_documents(archive, settings, worker._load(settings))[1] == 1
    archive.broken.clear()
    rounds(archive, settings)
    assert archive.state(number) == PRUEFEN
    assert archive.notes(number) == ["Bitte prüfen: Der Betrag steht nicht im Text."]


def test_values_of_a_person_stay(archive, settings):
    kept = archive.read(jahr=2023, objekt=HOUSE.name, text=TEXT.replace("Lindenstraße 12", "Haus"))
    finished = archive.read(status=HAND, brutto=Decimal("1.00"))
    before = json.dumps(archive.documents[finished])
    rounds(archive, settings)
    assert (archive.state(kept), archive.value(kept, model.JAHR)) == (AUTO, 2023)
    assert json.dumps(archive.documents[finished]) == before


def test_waiting_document_is_left_to_the_reader(archive, settings):
    number = archive.add(tags=[READ])
    state = rounds(archive, settings)
    assert archive.patches == [] and archive.state(number) is None
    assert state["wartend"] == 1


@pytest.mark.parametrize("name, tags", [("miete.XLSX", [READ]), ("miete.csv", []), ("scan.pdf", [READ, EXCEL])])
def test_tables_get_their_tag_and_no_state(archive, settings, name, tags):
    number = archive.add(name=name, tags=tags, kind=None, hours=5)
    rounds(archive, settings)
    assert archive.documents[number]["tags"] == [EXCEL]
    assert archive.state(number) is None and archive.notes(number) == []


# documents the reader has failed on ------------------------------------------


def test_document_without_text_is_shown_at_once(archive, settings):
    number = archive.add(text=" \n ", kind=None, tags=[READ])
    rounds(archive, settings)
    assert archive.state(number) == PRUEFEN and archive.documents[number]["tags"] == []
    assert "kein lesbarer Text" in archive.notes(number)[0]


def test_document_the_reader_left_behind_is_shown_after_two_hours(archive, settings):
    failed = archive.add(kind=None, tags=[READ])
    archive.read()
    state = rounds(archive, settings, hours=1.5)
    assert archive.state(failed) is None
    rounds(archive, settings, hours=1, state=state)
    assert archive.state(failed) == PRUEFEN and archive.value(failed, model.JAHR) == 2025
    assert archive.documents[failed]["tags"] == []  # otherwise the reader could overwrite typed-in values later


def test_long_queue_is_no_failure(archive, settings):
    archive.read()
    queue = [archive.add(kind=None, tags=[READ]) for _ in range(5)]
    state = rounds(archive, settings, hours=20)
    assert [archive.state(n) for n in queue] == [None] * 5
    # Nothing happens for a whole day: the first in line is shown, the others keep waiting.
    rounds(archive, settings, hours=5, state=state)
    assert [archive.state(n) for n in queue] == [PRUEFEN] + [None] * 4


def test_time_while_the_pc_was_off_does_not_count(archive, settings):
    failed = archive.add(kind=None, tags=[READ])
    archive.read()
    state = rounds(archive, settings)
    state["zeit"] = (NOW - timedelta(days=30)).isoformat()
    worker.judge_documents(archive, settings, state)
    assert archive.state(failed) is None


def test_document_finished_by_a_person_is_taken_from_the_reader(archive, settings):
    number = archive.add(tags=[READ], status=HAND, brutto=Decimal("5.00"))
    rounds(archive, settings)
    assert archive.documents[number]["tags"] == []
    assert archive.state(number) == HAND and archive.value(number, model.BRUTTO) == Decimal("5.00")


def test_document_that_was_never_read_is_shown_after_an_hour(archive, settings):
    new, old = archive.add(kind=None), archive.add(kind=None, hours=2)
    rounds(archive, settings)
    assert archive.state(new) is None
    assert archive.state(old) == PRUEFEN and "nicht automatisch gelesen" in archive.notes(old)[0]


# twins -----------------------------------------------------------------------


def test_later_twin_is_shown_with_the_number_of_the_first(archive, settings):
    first, second = archive.read(), archive.read(nummer="2025 - 1")
    rounds(archive, settings)
    assert [archive.state(first), archive.state(second)] == [AUTO, PRUEFEN]
    assert f"Dokument {first}:" in archive.notes(second)[0]


def test_twin_is_found_with_another_spelling_of_the_sender(archive, settings):
    archive.read(sender=1)
    second = archive.read(sender=2)
    rounds(archive, settings)
    assert archive.state(second) == PRUEFEN


def test_twin_is_found_if_the_later_one_was_read_first(archive, settings):
    first = archive.read()
    archive.read(status=AUTO)
    rounds(archive, settings)
    assert archive.state(first) == PRUEFEN


@pytest.mark.parametrize(
    "other",
    [
        {"nummer": "2025-2"},
        {"nummer": None},
        {"brutto": Decimal("119.01")},
        {"sender": 2, "created": "2025-04-14"},
        {"kind": "Sonstiges"},  # a reminder repeats the invoice, but does not count
    ],
)
def test_similar_documents_are_no_twins(archive, settings, other):
    archive.read(**other)
    second = archive.read()
    rounds(archive, settings)
    assert archive.state(second) == AUTO


def test_credit_note_twin_is_found_with_the_other_sign(archive, settings):
    text = TEXT.replace("Rechnung", "Gutschrift")
    archive.read(text=text, kind=GUTSCHRIFT)
    second = archive.read(text=text, kind=GUTSCHRIFT, brutto=Decimal("-119.00"))
    rounds(archive, settings)
    assert archive.state(second) == PRUEFEN


# again -----------------------------------------------------------------------


def test_judging_again_touches_only_what_the_worker_put_on_the_list(archive, settings, monkeypatch):
    monkeypatch.setattr(model, "properties", lambda: model.Properties((), ()))
    rental, by_hand = archive.read(), archive.read(nummer="7", status=PRUEFEN)
    unread = archive.add(kind=None, hours=2)
    done = archive.read(nummer="8", status=HAND, brutto=Decimal("1.00"))
    rounds(archive, settings)
    assert archive.state(rental) == archive.state(unread) == PRUEFEN

    monkeypatch.setattr(model, "properties", lambda: model.Properties((), (HOUSE,)))  # the property was added
    assert worker.judge_again(archive) == 2
    rounds(archive, settings)
    assert (archive.state(rental), archive.value(rental, model.OBJEKT)) == (AUTO, HOUSE.name)
    assert (archive.state(by_hand), archive.state(done)) == (PRUEFEN, HAND)
    assert archive.documents[unread]["tags"] == [READ]  # the reader gets another try


def test_decision_between_the_list_and_the_write_of_judging_again_stays(archive, settings, monkeypatch):
    """A person decides while the repeated check already holds its list of open documents."""
    rental, unread = archive.read(brutto=Decimal("19.00")), archive.add(kind=None, hours=2)
    rounds(archive, settings)
    assert archive.state(rental) == archive.state(unread) == PRUEFEN
    listed = archive.all

    def decided_meanwhile(path, **params):
        rows = list(listed(path, **params))
        if path == "documents/":
            archive.set_values(rental, {model.STATUS: HAND, model.BRUTTO: Decimal("119.00")})
            archive.set_values(unread, {model.STATUS: ABGELEGT})
        return iter(rows)

    monkeypatch.setattr(archive, "all", decided_meanwhile)
    assert worker.judge_again(archive) == 0
    assert (archive.state(rental), archive.value(rental, model.BRUTTO)) == (HAND, Decimal("119.00"))
    assert archive.state(unread) == ABGELEGT
    assert archive.documents[unread]["tags"] == []  # with the tag, the reader would overwrite what the person typed


# a whole round ---------------------------------------------------------------


def test_one_failure_does_not_stop_the_rest(archive, settings, others, capsys):
    broken, fine = archive.read(nummer="1"), archive.read(nummer="2")
    archive.broken.add(broken)
    done = []

    def fails(*_):
        raise OSError("C:/Steuer/geheim.xlsx")

    others.write_reports, others.sync_rows = fails, lambda *_: done.append(1)
    state = worker.cycle(archive, settings)
    assert archive.state(fine) == AUTO and done == [1]
    assert state["fehler"] == ["Belege", "Übersicht"]
    assert state["belege"] == {AUTO: 1} and state["tabellen"] == {"neu": 1}
    assert "geheim" not in capsys.readouterr().out
    saved = (settings.data_dir / "worker" / "worker.json").read_text("utf-8")
    assert json.loads(saved) == state
    assert not any(secret in saved for secret in ("119", "Linden", "geheim", "a.pdf"))


def test_lost_connection_ends_the_step_but_is_recorded(archive, settings, others, monkeypatch):
    def gone(*_, **__):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(archive, "all", gone)
    assert worker.cycle(archive, settings)["fehler"] == ["Belege"]


def test_other_document_types_are_filed(archive, settings):
    number = archive.read(kind="Sonstiges", brutto=None)
    rounds(archive, settings)
    assert (archive.state(number), archive.value(number, model.OBJEKT)) == (ABGELEGT, HOUSE.name)


def test_property_unknown_to_the_archive_is_shown(archive, settings, monkeypatch):
    new = model.Property("Rosenweg 3", ("Rosenweg 3",), "", ())
    monkeypatch.setattr(model, "properties", lambda: model.Properties((), (new,)))
    number = archive.read(text=TEXT.replace("Lindenstraße 12", "Rosenweg 3"))
    rounds(archive, settings)
    assert archive.state(number) == PRUEFEN and "start.cmd" in archive.notes(number)[0]


def test_status_a_person_sets_during_the_check_stays(archive, settings, others, monkeypatch):
    number = archive.read()

    def person(*_):
        archive.set_values(number, {model.STATUS: model.HAND})

    monkeypatch.setattr(worker, "find_twin", person)
    worker.cycle(archive, settings)
    assert archive.state(number) == model.HAND


def test_second_process_waits_for_the_first(settings, monkeypatch, capsys):
    monkeypatch.setattr(worker, "BEAT", 0.02)
    monkeypatch.setattr(worker, "DEAD", 0.4)
    order = []

    def second():
        with worker.alone(settings):
            order.append("second")

    other = threading.Thread(target=second)
    with worker.alone(settings):
        other.start()
        time.sleep(1)  # longer than DEAD: the signs of life keep the lock
        order.append("first")
    other.join(5)
    assert order == ["first", "second"]
    assert "Ich warte" in capsys.readouterr().out
    assert not (settings.data_dir / "worker" / worker.LOCK_FILE).exists()


def test_stopped_while_waiting_does_not_touch_the_work_of_the_other(archive, settings, others, monkeypatch):
    monkeypatch.setattr(worker, "STOP", threading.Event())
    lock = settings.data_dir / "worker" / worker.LOCK_FILE
    lock.parent.mkdir()
    lock.write_text("7")
    worker.STOP.set()
    with pytest.raises(KeyboardInterrupt):
        worker.cycle(archive, settings)
    assert lock.read_text() == "7" and [p.name for p in lock.parent.iterdir()] == [worker.LOCK_FILE]


def test_lock_of_a_crashed_process_is_taken_over(settings, monkeypatch):
    monkeypatch.setattr(worker, "BEAT", 0.02)
    monkeypatch.setattr(worker, "DEAD", 0.2)
    lock = settings.data_dir / "worker" / worker.LOCK_FILE
    lock.parent.mkdir()
    lock.write_text("7")
    with pytest.raises(ValueError), worker.alone(settings):
        raise ValueError
    assert not lock.exists()  # released after an error as well


def test_cycle_works_alone(archive, settings, others, monkeypatch):
    lock = settings.data_dir / "worker" / worker.LOCK_FILE
    held = []
    others.sync_rows = lambda *_: held.append(lock.exists())
    worker.cycle(archive, settings)
    assert held == [True] and not lock.exists()


def test_lock_that_cannot_be_deleted_hides_no_error(settings, monkeypatch):
    def busy(*_, **__):
        raise PermissionError

    monkeypatch.setattr(worker.Path, "unlink", busy)
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    with pytest.raises(ValueError), worker.alone(settings):
        raise ValueError
