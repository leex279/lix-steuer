"""Import, workbooks and the worker's filters against a real Paperless. Without scans, which would be slow."""

from __future__ import annotations

import time
import uuid
import zipfile
from argparse import Namespace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook
from reportlab.pdfgen.canvas import Canvas

from steuer import importer, model, worker
from steuer.model import AUTO, HAND, PRUEFEN
from steuer.paperless import Paperless
from steuer.settings import Settings


@pytest.fixture
def own(settings, tmp_path) -> Settings:
    """The test project, but with own folders for state files and workbooks, and the interval of a real installation."""
    (tmp_path / "excel").mkdir()
    changes = {"DATA_DIR": str(tmp_path / "data"), "EXCEL_DIR": str(tmp_path / "excel"), "WORKER_SECONDS": "900"}
    return Settings(settings.values | changes)


@pytest.fixture
def client(settings) -> Paperless:
    return Paperless(settings.paperless_url, settings["WORKER_TOKEN"])


@pytest.fixture(autouse=True)
def clean_up(admin):
    """Other tests of this project must not find these documents."""

    def ids() -> set[int]:
        return {d["id"] for d in admin.all("documents/", fields="id")}

    before = ids()
    yield
    for number in ids() - before:
        admin.delete(f"documents/{number}/")


@pytest.fixture(scope="session")
def tags(admin) -> dict[str, int]:
    return {name: tag["id"] for name, tag in admin.by_name("tags/").items()}


def table(path: Path, *values) -> None:
    book = Workbook()
    book.active.append(values)
    book.save(path)


def snapshot(folder: Path) -> dict:
    files = [p for p in folder.rglob("*") if p.is_file()]
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, importer.checksum(p)) for p in files}


def noted(paperless: Paperless, text: str) -> list[dict]:
    """Documents with a note that contains this text."""
    documents = paperless.all("documents/", fields="id,tags,notes,versions,content", ordering="id")
    return [d for d in documents if any(text in n["note"] for n in d["notes"])]


def test_import_copies_once_and_leaves_the_source_alone(own, admin, tags, tmp_path, monkeypatch, capsys):
    mark, folder = uuid.uuid4().hex, tmp_path / f"Ablage {uuid.uuid4().hex}" / "2025"
    folder.mkdir(parents=True)
    page = Canvas(str(folder / "geheim.pdf"))
    page.drawString(72, 700, f"Rechnung vom 14.03.2025 {mark}")
    page.save()
    (folder / "mail.eml").write_text(f"From: a@example.org\nSubject: Rechnung\n\nText {mark}\n", "utf-8")
    (folder / "liste.CSV").write_text(f"Datum;Betrag;{mark}\n14.03.2025;850,00\n", "utf-8")
    table(folder / "miete.xlsx", "Miete", 850, mark)
    (folder / "kopie.xlsx").write_bytes((folder / "miete.xlsx").read_bytes())
    with zipfile.ZipFile(folder / "alles.zip", "w") as z:
        z.writestr("a.txt", mark)
    before = snapshot(folder)
    monkeypatch.setattr(importer.config, "load", lambda: own)

    args = Namespace(ordner=folder.parent, year=2025, go=False)
    assert importer.run(args) == 0
    assert noted(admin, folder.parent.name) == []

    args.go = True
    assert importer.run(args) == 0
    shown = capsys.readouterr().out
    assert "3 Dateien übernommen, 1 waren schon" in shown and "geheim" not in shown
    documents = noted(admin, folder.parent.name)
    assert len(documents) == 3 and all(mark in d["content"] for d in documents)
    assert sorted(len(d["notes"]) for d in documents) == [1, 1, 2]
    assert sorted(d["tags"] == [tags[model.TAG_EXCEL]] for d in documents) == [False, True, True]

    assert importer.run(args) == 0
    assert "0 Dateien übernommen, 4 waren schon" in capsys.readouterr().out
    assert len(noted(admin, folder.parent.name)) == 3
    assert snapshot(folder) == before


def test_changed_workbook_stays_one_document_with_new_text(own, client, admin, tags, tmp_path):
    name, old, new = (uuid.uuid4().hex for _ in range(3))
    file = tmp_path / "excel" / "2025" / f"{name}.xlsx"
    file.parent.mkdir()
    table(file, "Miete", old)
    assert importer.sync_workbooks(client, own)["neu"] == 1
    table(file, "Miete", new)
    assert importer.sync_workbooks(client, own)["aktualisiert"] == 1
    assert importer.sync_workbooks(client, own) == {"abgelehnt": 0, "offen": 0}

    (document,) = noted(admin, name)
    assert new in document["content"] and old not in document["content"]
    assert len(document["versions"]) == 2 and document["tags"] == [tags[model.TAG_EXCEL]]
    assert admin.get("documents/", text=new, fields="id")["count"] == 1  # the search of the chat finds it
    assert admin.get("documents/", text=old, fields="id")["count"] == 0


def test_deleted_workbook_stays_deleted(own, client, admin, tmp_path):
    file = tmp_path / "excel" / f"{uuid.uuid4().hex}.csv"
    file.write_text(f"Miete;{file.stem}\n", "utf-8")
    importer.sync_workbooks(client, own)
    (document,) = noted(admin, file.stem)
    admin.delete(f"documents/{document['id']}/")
    assert importer.sync_workbooks(client, own)["abgelehnt"] == 1
    assert importer.sync_workbooks(client, own)["abgelehnt"] == 1
    assert noted(admin, file.stem) == []


class Reader:
    """Uploads an invoice and writes values in one request, as Paperless-AI does."""

    def __init__(self, admin: Paperless, tags: dict[str, int], folder: Path):
        self.admin, self.tags, self.folder = admin, tags, folder
        self.kinds = {name: kind["id"] for name, kind in admin.by_name("document_types/").items()}

    def upload(self, text: str) -> int:
        file = self.folder / f"{uuid.uuid4().hex}.txt"
        file.write_text(f"{text}\n{file.stem}\n", "utf-8")
        return self.admin.wait_task(self.admin.upload(file))["result_data"]["document_id"]

    def read(self, number: int, **values) -> int:
        fields = {model.KATEGORIE: "Werbungskosten", **values}
        self.admin.set_values(number, fields)
        left = [t for t in self.admin.get(f"documents/{number}/")["tags"] if t != self.tags[model.TAG_READ]]
        kind = self.kinds[model.RECHNUNG]
        self.admin.patch(f"documents/{number}/", {"tags": left, "document_type": kind, "created": "2025-03-14"})
        return number

    def state(self, number: int) -> tuple[str | None, list[str]]:
        document = self.admin.get(f"documents/{number}/")
        return self.admin.values(document)[model.STATUS], [n["note"] for n in document["notes"]]


def test_worker_judges_what_the_reader_has_read(own, client, admin, tags, tmp_path):
    reader, key = Reader(admin, tags, tmp_path), uuid.uuid4().hex
    text = "Rechnung vom 14.03.2025\nGesamtbetrag 1.190,00 €"
    gross = {model.BRUTTO: Decimal("1190.00"), model.NUMMER: key}

    correct = reader.read(reader.upload(text), **gross)
    twin = reader.read(reader.upload(text), **gross)
    wrong = reader.read(reader.upload(text), **{model.BRUTTO: Decimal("190.00")})
    emptied = reader.read(reader.upload(text), **{model.BRUTTO: Decimal("1190.00"), model.STATUS: None})
    by_hand = reader.read(reader.upload(text), **{model.BRUTTO: Decimal("5.00"), model.STATUS: HAND})
    # Last, because the real reader of the test project needs only half a minute until it has read this one.
    waiting = reader.upload(text)

    worker.judge_documents(client, own, worker._load(own))

    assert reader.state(waiting) == (None, [])
    assert reader.state(correct) == (AUTO, [])
    assert reader.state(emptied) == (AUTO, [])
    assert reader.state(by_hand) == (HAND, [])
    status, (note,) = reader.state(twin)
    assert status == PRUEFEN and f"Dokument {correct}:" in note
    status, (note,) = reader.state(wrong)
    assert status == PRUEFEN and "Der Betrag steht nicht im Text" in note
    assert admin.values(admin.get(f"documents/{correct}/"))[model.JAHR] == 2025

    # Judged again after a correction, without touching what a person has decided.
    admin.set_values(wrong, {model.BRUTTO: Decimal("1190.00")})
    worker.judge_again(client)
    worker.judge_documents(client, own, worker._load(own))
    assert reader.state(wrong)[0] == AUTO
    assert reader.state(twin)[0] == PRUEFEN and len(reader.state(twin)[1]) == 1
    assert reader.state(by_hand) == (HAND, [])


def test_document_the_reader_cannot_read_ends_up_on_the_list(own, client, admin, tags, tmp_path):
    reader = Reader(admin, tags, tmp_path)
    failed = reader.upload("Rechnung vom 14.03.2025, an der das Lesen scheitert")
    without_text = reader.upload("")
    admin.patch(f"documents/{without_text}/", {"content": ""})
    reader.read(reader.upload("Rechnung vom 14.03.2025\nGesamtbetrag 10,00 €"), **{model.BRUTTO: Decimal("10.00")})
    state = worker._load(own)
    for _ in range(12):
        worker.judge_documents(client, own, state)
        state["zeit"] = datetime.fromtimestamp(time.time() - 900).astimezone().isoformat()
    status, (note,) = reader.state(failed)
    assert status == PRUEFEN and "nicht automatisch gelesen" in note
    assert tags[model.TAG_READ] not in admin.get(f"documents/{failed}/")["tags"]
    status, (note,) = reader.state(without_text)
    assert status == PRUEFEN and "kein lesbarer Text" in note
