"""What an import would take, and how it copes with duplicates, failures and interruptions."""

from __future__ import annotations

import hashlib
import json
import os
from argparse import Namespace
from datetime import datetime
from pathlib import Path

import pytest

from steuer import importer, model
from steuer.paperless import PaperlessError
from steuer.settings import Settings


def write(path: Path, content: str = "x", year: int = 2023) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, "utf-8")
    stamp = datetime(year, 6, 1).timestamp()
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def source(tmp_path):
    top = tmp_path / "Ablage"
    write(top / "2024" / "geheim-dach.pdf")
    write(top / "2024" / "Belege 2025" / "quittung.JPG")
    write(top / "Scan_20250314_101500.png")
    write(top / "ohne-jahr.docx", year=2025)
    write(top / "alt.pdf", year=2019)
    write(top / "mail.eml", year=2025)
    write(top / "2025" / "miete.xlsx")
    write(top / "2025" / "~$miete.xlsx")
    write(top / "2025" / "alles.zip")
    write(top / "2025" / "OHNE")
    write(top / "2025" / "leer.pdf", content="")
    return top


def names(paths):
    return sorted(p.name for p in paths)


def test_all_supported_types_are_taken_and_the_rest_is_listed(source):
    plan = importer.find([source], [], None)
    assert len(plan.files) == 6
    assert {p.name: why for p, why in plan.skipped.items()} == {
        "mail.eml": importer.MAIL_HINT,  # the archive would lose the invoice attached to it
        "~$miete.xlsx": "Sperrdatei von Office",
        "alles.zip": ".zip",
        "OHNE": "ohne Endung",
        "leer.pdf": "leere Datei",
    }


def test_year_comes_from_the_closest_name_and_else_from_the_file_date(source):
    plan = importer.find([source], [], 2025)
    assert names(plan.files) == ["Scan_20250314_101500.png", "miete.xlsx", "ohne-jahr.docx", "quittung.JPG"]
    assert plan.rules == {"Name": 3, "Datum": 1}
    assert names(plan.other_years) == ["alt.pdf", "geheim-dach.pdf"]
    text = importer.summary(plan, 2025)
    assert "3 am Datei- oder Ordnernamen, 1 am Dateidatum" in text and "Andere Jahre: 2" in text


@pytest.mark.parametrize(
    "name, years",
    [
        ("Nebenkosten 2023-2024.pdf", {2023, 2024}),
        ("Rechnung 120245.pdf", set()),
        ("Plan 2099.pdf", set()),
        ("2025-03-14 Dach.pdf", {2025}),
        ("2025/03/Dach 2024.pdf", {2024}),
    ],
)
def test_years_in_names(name, years):
    assert importer.years_of(Path(name)) == years


def test_overlapping_folders_and_own_folders(source):
    assert len(importer.find([source, source / "2024"], [], None).files) == 6
    assert len(importer.find([source], [source / "2025"], None).files) == 5
    inside = importer.find([source / "2024"], [source], None)
    assert inside.files == [] and "selbst benutzt" in importer.summary(inside, None)


@pytest.mark.parametrize("excel", ["2025", "2025/..", "."])
def test_workbooks_of_the_excel_folder_are_left_to_the_sync(source, excel):
    write(source / "2025" / "dach.pdf")
    write(source / "2025" / "Listen" / "kosten.ODS")
    workbooks = source / excel
    if os.name == "nt":
        workbooks = Path(str(workbooks).upper())
    plan = importer.find([source], [], None, workbooks)
    assert names(plan.synced) == ["kosten.ODS", "miete.xlsx"]
    assert len(plan.files) == 6 and "dach.pdf" in names(plan.files)  # everything else there is imported
    assert "2 Dateien werden schon über den Excel-Ordner übernommen" in importer.summary(plan, None)
    assert names(importer.find([source / "2025"], [], 2025, source).files) == ["dach.pdf"]
    assert importer.find([source], [], None, source / "2024").synced == []


def test_preview_changes_nothing_and_shows_no_names(source, tmp_path, monkeypatch, capsys):
    settings = Settings({"DATA_DIR": str(tmp_path / "data"), "IMPORT_DIRS": str(source), "WORKER_TOKEN": "t"})
    monkeypatch.setattr(importer.config, "load", lambda: settings)
    monkeypatch.setattr(importer, "upload_all", lambda *_: pytest.fail("a preview must not upload"))
    assert importer.run(Namespace(ordner=None, year=None, go=False)) == 0
    shown = capsys.readouterr().out
    assert "Gefunden: 6 Dateien" in shown and "Übersprungen: 5" in shown and ".zip" in shown and "--go" in shown
    assert "1 E-Mail-Dateien: bitte öffnen und den Anhang in den Eingang legen" in shown
    assert "dach" not in shown and "miete" not in shown
    listed = (tmp_path / "data" / "import-vorschau.txt").read_text("utf-8")
    assert "geheim-dach.pdf" in listed and "alles.zip" in listed


def test_missing_folder_is_explained(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(importer.config, "load", lambda: Settings({"DATA_DIR": str(tmp_path)}))
    assert importer.run(Namespace(ordner=tmp_path / "weg", year=None, go=True)) == 1
    assert "nicht erreichbar" in capsys.readouterr().out
    assert importer.run(Namespace(ordner=None, year=None, go=True)) == 1


# archive in memory -----------------------------------------------------------


class Archive:
    """Takes files like Paperless: the same content only once, every upload is a task."""

    def __init__(self):
        self.documents: dict[int, dict] = {}
        self.trash: set[str] = set()
        self.tasks: dict[str, dict] = {}
        self.refused: set[str] = set()
        self.slow = False

    def by_name(self, path):
        return {model.TAG_EXCEL: {"id": 2}}

    def sums(self):
        return {v["checksum"]: d["id"] for d in self.documents.values() for v in d["versions"]}

    def _task(self, file, root=None, **form):
        content = file.read()
        digest = hashlib.sha256(content).hexdigest()
        if digest in self.trash or digest in self.sums():
            twin = {"duplicate_of": self.sums().get(digest, 0), "duplicate_in_trash": digest in self.trash}
            task = {"status": "failure", "result_data": twin}
        elif b"kaputt" in content:
            task = {"status": "failure", "result_data": {"error_message": "geheim"}}
        elif root:
            self.documents[root]["versions"].insert(0, {"checksum": digest})
            task = {"status": "success", "result_data": {"document_id": 99}}
        else:
            number = len(self.documents) + 1
            versions = [{"checksum": digest}]
            self.documents[number] = {"id": number, "versions": versions, "notes": [], **form}
            task = {"status": "success", "result_data": {"document_id": number}}
        self.tasks[name := str(len(self.tasks))] = task
        return name

    def upload(self, file, **form):
        if file.suffix in self.refused:
            raise PaperlessError(400, "POST", "documents/post_document/")
        with file.open("rb") as f:
            return self._task(f, **form)

    def request(self, method, path, files):
        return self._task(files["document"][1], root=int(path.split("/")[1]))

    def wait_task(self, task, timeout):
        if self.slow or task not in self.tasks:
            raise TimeoutError
        return self.tasks[task]

    def all(self, path, **params):
        return iter([json.loads(json.dumps(d)) for d in self.documents.values()])

    def get(self, path, **params):
        if path == "documents/":
            return {
                "results": [
                    d for d in self.documents.values() if d["versions"][-1]["checksum"] == params["checksum__iexact"]
                ]
            }
        if path == "tasks/":
            return {"count": int(params["task_id"] in self.tasks)}
        number = int(path.split("/")[1])
        if path.endswith("/root/"):
            return {"root_id": number}
        return self.documents[number]["notes"] if path.endswith("/notes/") else self.documents[number]

    def post(self, path, data):
        self.documents[int(path.split("/")[1])]["notes"].append(data)

    def notes(self, number):
        return [n["note"] for n in self.documents[number]["notes"]]


def test_import_notes_the_origin_and_counts_duplicates(tmp_path):
    archive = Archive()
    first, twin = write(tmp_path / "a.pdf", "eins"), write(tmp_path / "b.pdf", "eins")
    table, bad, trashed = (
        write(tmp_path / "c.csv"),
        write(tmp_path / "d.pdf", "kaputt"),
        write(tmp_path / "e.pdf", "weg"),
    )
    odd = write(tmp_path / "f.heic", "foto")
    archive.refused.add(".heic")
    archive.trash.add(importer.checksum(trashed))
    files = [first, twin, table, bad, trashed, odd]

    done, failed = importer.upload_all(archive, files)
    assert done == {"neu": 2, "vorhanden": 1, "fehler": 2, "papierkorb": 1}
    assert failed == [odd, bad]
    assert sorted(archive.notes(1)) == [f"Original: {first}", f"Original: {twin}"]
    assert "tags" not in archive.documents[1] and archive.documents[2]["tags"] == 2

    again, _ = importer.upload_all(archive, files)
    assert again == {"vorhanden": 3, "fehler": 2, "papierkorb": 1}
    assert len(archive.documents) == 2 and len(archive.notes(1)) == 2


def test_repeated_import_adds_the_note_an_interrupted_one_missed(tmp_path):
    archive, file = Archive(), write(tmp_path / "a.pdf")
    archive.upload(file)  # arrived, but the program ended before the note
    importer.upload_all(archive, [file])
    assert archive.notes(1) == [f"Original: {file}"]


def test_trouble_of_the_archive_is_not_blamed_on_the_files(tmp_path, monkeypatch, capsys):
    source, data = write(tmp_path / "Ablage" / "a.pdf").parent, tmp_path / "data"
    monkeypatch.setattr(importer.config, "load", lambda: Settings({"DATA_DIR": str(data), "WORKER_TOKEN": "t"}))
    archive = Archive()
    monkeypatch.setattr(importer, "Paperless", lambda *_: archive)
    monkeypatch.setattr(Settings, "paperless_url", "http://localhost:1")

    def restarting(*_, **__):
        raise PaperlessError(503, "POST", "documents/post_document/")

    monkeypatch.setattr(archive, "upload", restarting)
    assert importer.run(Namespace(ordner=source, year=None, go=True)) == 1
    assert "antwortet nicht" in capsys.readouterr().out
    assert not (data / "import-fehler.txt").exists()


# workbooks -------------------------------------------------------------------


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "excel").mkdir()
    return Settings({"DATA_DIR": str(tmp_path / "data"), "EXCEL_DIR": str(tmp_path / "excel")})


def test_changed_workbook_stays_one_document(settings, tmp_path):
    archive, file = Archive(), tmp_path / "excel" / "2025" / "Miete.xlsx"
    write(file, "eins")
    write(tmp_path / "excel" / "~$Miete.xlsx")
    assert importer.sync_workbooks(archive, settings) == {"neu": 1, "abgelehnt": 0, "offen": 0}
    assert importer.sync_workbooks(archive, settings) == {"abgelehnt": 0, "offen": 0}
    write(file, "zwei")
    assert importer.sync_workbooks(archive, settings) == {"aktualisiert": 1, "abgelehnt": 0, "offen": 0}
    assert len(archive.documents) == 1 and archive.documents[1]["title"] == "2025 - Miete"
    assert archive.documents[1]["versions"][0]["checksum"] == importer.checksum(file)
    assert archive.notes(1) == ["Excel-Ordner: 2025/Miete.xlsx"]


def test_renamed_workbook_and_lost_state_file(settings, tmp_path):
    archive, file = Archive(), write(tmp_path / "excel" / "Miete.xlsx", "eins")
    importer.sync_workbooks(archive, settings)
    (tmp_path / "data" / "worker" / "tabellen.json").unlink()
    file = file.rename(file.with_name("Mieten.xlsx"))
    importer.sync_workbooks(archive, settings)
    write(file, "zwei")
    importer.sync_workbooks(archive, settings)
    assert len(archive.documents) == 1 and len(archive.documents[1]["versions"]) == 2


def test_copy_of_a_workbook_gets_its_own_document_when_it_changes(settings, tmp_path):
    archive = Archive()
    first, copy = (write(tmp_path / "excel" / name, "eins") for name in ("a.xlsx", "b.xlsx"))
    importer.sync_workbooks(archive, settings)
    importer.sync_workbooks(archive, settings)
    assert len(archive.documents) == 1
    write(copy, "zwei")
    importer.sync_workbooks(archive, settings)
    write(copy, "drei")
    write(first, "vier")
    importer.sync_workbooks(archive, settings)
    newest = {d["versions"][0]["checksum"] for d in archive.documents.values()}
    assert newest == {importer.checksum(first), importer.checksum(copy)}


@pytest.mark.parametrize("content", ["kaputt", "eins"])
def test_refused_workbook_is_not_sent_again_until_it_changes(settings, tmp_path, content):
    archive, file = Archive(), write(tmp_path / "excel" / "Miete.xlsx", "eins")
    importer.sync_workbooks(archive, settings)
    write(file, "zwei")
    importer.sync_workbooks(archive, settings)
    write(file, content)  # damaged, or an old state copied back
    assert importer.sync_workbooks(archive, settings)["abgelehnt"] == 1
    sent = len(archive.tasks)
    assert importer.sync_workbooks(archive, settings)["abgelehnt"] == 1
    assert len(archive.tasks) == sent
    write(file, "drei")
    assert importer.sync_workbooks(archive, settings) == {"aktualisiert": 1, "abgelehnt": 0, "offen": 0}
    assert len(archive.documents) == 1


def test_busy_archive_does_not_get_the_same_workbook_twice(settings, tmp_path):
    archive = Archive()
    write(tmp_path / "excel" / "Miete.xlsx", "eins")
    archive.slow = True
    assert importer.sync_workbooks(archive, settings)["offen"] == 1
    assert importer.sync_workbooks(archive, settings)["offen"] == 1
    assert len(archive.tasks) == 1
    archive.slow = False
    assert importer.sync_workbooks(archive, settings) == {"neu": 1, "abgelehnt": 0, "offen": 0}
    assert archive.notes(1) == ["Excel-Ordner: Miete.xlsx"]


def test_workbook_open_in_another_program_waits(settings, tmp_path, monkeypatch):
    archive = Archive()
    write(tmp_path / "excel" / "Miete.xlsx", "eins")
    original = importer.checksum

    def locked(path):
        raise PermissionError(path)

    monkeypatch.setattr(importer, "checksum", locked)
    assert importer.sync_workbooks(archive, settings)["gesperrt"] == 1
    monkeypatch.setattr(importer, "checksum", original)
    assert importer.sync_workbooks(archive, settings)["neu"] == 1


def test_no_workbook_folder_is_fine(tmp_path):
    assert importer.sync_workbooks(Archive(), Settings({"DATA_DIR": str(tmp_path)})) == {}
