"""Made-up data only. A fake Paperless answers behind the real client, so wrong field names fail here."""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from openpyxl import load_workbook

from steuer import model, records, report, settings, worker
from steuer.paperless import Paperless
from steuer.settings import Settings

FIELD_IDS = {name: i for i, name in enumerate(model.FIELDS, 1)}
OPTIONS = {
    model.KATEGORIE: list(model.categories()) + ["Alte Kategorie"],
    model.OBJEKT: ["Lindenstraße 12", "Am Markt 3", "Gartenweg 7", "Hafenstraße 21"],
    model.STATUS: list(model.STATES),
}


class FakePaperless(Paperless):
    """The real client with made-up answers. Honours `fields` and pages like Paperless 3.6."""

    def __init__(self) -> None:
        super().__init__("http://paperless.test", "x")
        self.http = httpx.Client(base_url="http://paperless.test/api/", transport=httpx.MockTransport(self._answer))
        self.senders: list[str] = []
        self.documents: list[dict] = []

    def add(self, created: str, sender: str, title: str, *, type: str = model.RECHNUNG, **values) -> int:
        """`values` use the field names of model.py; amounts are strings like "1190.00"."""
        if sender not in self.senders:
            self.senders.append(sender)
        custom = []
        for name, value in values.items():
            if name in OPTIONS and value is not None:
                value = f"opt{OPTIONS[name].index(value)}"
            elif model.FIELDS[name] == "monetary" and value is not None:
                value = f"EUR{value}"
            custom.append({"field": FIELD_IDS[name], "value": value})
        document = {
            "id": 100 + len(self.documents),
            "title": title,
            "content": "geheimer Text " * 1000,
            "created": created,
            "added": "2025-08-01T10:00:00+02:00",
            "correspondent": self.senders.index(sender) + 1,
            "document_type": model.DOCUMENT_TYPES.index(type) + 1,
            "tags": [],
            "custom_fields": custom,
        }
        self.documents.append(document)
        return document["id"]

    def _answer(self, request: httpx.Request) -> httpx.Response:
        query = request.url.params
        rows = {
            "/api/custom_fields/": [
                {"id": FIELD_IDS[name], "name": name, "data_type": kind,
                 "extra_data": {"select_options": [{"id": f"opt{i}", "label": label}
                                                   for i, label in enumerate(OPTIONS.get(name, []))]}}
                for name, kind in model.FIELDS.items()
            ],
            "/api/correspondents/": [{"id": i, "name": n} for i, n in enumerate(self.senders, 1)],
            "/api/document_types/": [{"id": i, "name": n} for i, n in enumerate(model.DOCUMENT_TYPES, 1)],
            "/api/documents/": self.documents,
        }[request.url.path]  # fmt: skip
        if "fields" in query:
            wanted = query["fields"].split(",")
            rows = [{k: v for k, v in row.items() if k in wanted} for row in rows]
        elif request.url.path == "/api/documents/":
            raise AssertionError("The document text must not be loaded.")
        page, size = int(query["page"]), int(query["page_size"])
        more = "next" if len(rows) > page * size else None
        return httpx.Response(200, json={"results": rows[(page - 1) * size : page * size], "next": more})


def landlord() -> FakePaperless:
    """Four properties, one year, about 25 documents, with every case that must not slip into a sum."""
    p = FakePaperless()
    linde, markt, garten, hafen = OPTIONS[model.OBJEKT]

    def add(created, sender, title, category, place=None, gross=None, status=model.AUTO, number=None, net=None,
            vat=None, type=model.RECHNUNG, year=2025):  # fmt: skip
        p.add(created, sender, title, type=type, Steuerkategorie=category, Objekt=place, Brutto=gross, Netto=net,
              MwSt=vat, Prüfstatus=status, Rechnungsnummer=number, Steuerjahr=year)  # fmt: skip

    for place, rent in ((linde, "14400.00"), (markt, "9960.00"), (garten, "11280.00"), (hafen, "7200.00")):
        add("2025-12-31", "Hausverwaltung Sonnenschein", f"Mieteinnahmen {place}", "Vermietung Einnahmen", place, rent,
            model.HAND)  # fmt: skip
    add("2025-03-14", "Dachdeckerei Muster GmbH", "Dachreparatur nach Sturm", "Vermietung Instandhaltung", linde,
        "1190.00", number="RE-2025-118", net="1000.00", vat="190.00")  # fmt: skip
    add("2025-03-28", "Dachdeckerei Muster GmbH", "Gutschrift Dachziegel", "Vermietung Instandhaltung", linde,
        "119.00", number="GS-2025-009", net="100.00", vat="19.00", type=model.GUTSCHRIFT)  # fmt: skip
    add("2025-04-02", "Sanitär Beispiel & Söhne", "Austausch Durchlauferhitzer", "Vermietung Instandhaltung", markt,
        "843.71", number="4711", net="709.00", vat="134.71")  # fmt: skip
    add("2025-04-09", "Malerbetrieb Farbenfroh", "Anstrich Treppenhaus", "Vermietung Instandhaltung", hafen,
        "2380.00", number="2025/077", net="2000.00", vat="380.00")  # fmt: skip
    add("2025-05-06", "Elektro Blitz", "Neue Klingelanlage", "Vermietung Instandhaltung", garten, "499.80",
        model.PRUEFEN, number="E-5521", net="420.00", vat="78.90")  # fmt: skip
    add("2025-05-19", "Gartenbau Grünmann", "Heckenschnitt", "Vermietung Instandhaltung", None, "238.00",
        model.PRUEFEN, number="31")  # fmt: skip
    for place, tax in ((linde, "412.55"), (markt, "298.10"), (garten, "356.00"), (hafen, "187.35")):
        add("2025-02-15", "Stadt Musterstadt", f"Grundsteuer {place}", "Vermietung Betriebskosten", place, tax)
    add("2025-06-30", "Stadtwerke Musterstadt", "Wasser und Abwasser", "Vermietung Betriebskosten", linde, "963.20",
        number="SW-88812", net="900.19", vat="63.01")  # fmt: skip
    add("2025-09-12", "Schornsteinfeger Glück", "Feuerstättenschau", "Vermietung Betriebskosten", markt, "86.40",
        number="F-204")  # fmt: skip
    add("2025-12-30", "Musterbank eG", "Zinsbescheinigung Darlehen", "Vermietung Zinsen", linde, "3184.90", model.HAND,
        type="Bescheinigung")  # fmt: skip
    add("2025-12-30", "Musterbank eG", "Zinsbescheinigung Darlehen Markt", "Vermietung Zinsen", markt, "2050.45",
        model.ABGELEGT, type="Bescheinigung")  # fmt: skip
    add("2025-11-03", "Hausverwaltung Sonnenschein", "Verwaltervergütung", "Vermietung Verwaltung", hafen, "428.40",
        number="HV-12", net="360.00", vat="68.40")  # fmt: skip
    add("2025-07-21", "Küchenhaus Beispiel", "Einbauküche Wohnung 2", "Vermietung Anschaffung", garten, "6545.00",
        number="K-9001", net="5500.00", vat="1045.00")  # fmt: skip
    add("2025-08-04", "Malerbetrieb Farbenfroh", "Anstrich Wohnzimmer", "Handwerker und Haushalt", None, "714.00",
        number="2025/131", net="600.00", vat="114.00")  # fmt: skip
    add("2025-10-10", "Tierheim Musterstadt", "Spende", "Spenden", None, "150.00", model.HAND)
    add("2025-10-12", "Möbelhaus Beispiel", "Werbung Herbst", "Nicht steuerrelevant", None, "99.00")
    add("2025-10-13", "Unbekannt", '=HYPERLINK("http://boese.test")', "Unklar", None, "12.00", model.PRUEFEN)
    add("2025-11-30", "Finanzamt Musterstadt", "Vorauszahlungsbescheid", "Nicht steuerrelevant", None, None,
        model.ABGELEGT, type="Bescheinigung")  # fmt: skip
    return p


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Own folders, four rented properties, and the view of the PC (not of the container)."""
    monkeypatch.delenv("STEUER_IM_CONTAINER", raising=False)
    for name in ("berichte", "daten", "eingang", "excel", "sicherung"):
        (tmp_path / name).mkdir()
    items = tuple(model.Property(n, (n,), "", ()) for n in OPTIONS[model.OBJEKT])
    monkeypatch.setattr(model, "properties", lambda path=None: model.Properties((), items))
    return Settings(
        {
            "REPORT_DIR": str(tmp_path / "berichte"),
            "DATA_DIR": str(tmp_path / "daten"),
            "INBOX_DIR": str(tmp_path / "eingang"),
            "EXCEL_DIR": str(tmp_path / "excel"),
            "BACKUP_DIR": str(tmp_path / "sicherung"),
            "PORT_ARCHIV": "8010",
        }
    )


def opened(config: Settings, year: int = 2025):
    return load_workbook(config.dir("REPORT_DIR") / f"Steuer-{year}.xlsx")


def table(ws, first: str) -> dict[str, dict[str, object]]:
    """Rows below the heading `first`, by their first cell."""
    head = next(row for row in ws.iter_rows() if row[0].value == first)
    names = [c.value for c in head]
    rows = ws.iter_rows(min_row=head[0].row + 1, values_only=True)
    return {str(r[0]): dict(zip(names, r, strict=True)) for r in rows if r[0]}


def cents(value: object) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def test_sums_count_only_checked_documents(config):
    assert report.write_reports(landlord(), config) == [2025]
    ws = opened(config)["Übersicht"]
    rows = {r[0]: r for r in ws.iter_rows(values_only=True) if r[0]}
    assert cents(rows["Vermietung Einnahmen"][1]) == Decimal("42840.00")
    # 1190.00 - 119.00 + 843.71 + 2380.00; the two documents to check (499.80 and 238.00) are only counted as open
    assert cents(rows["Vermietung Instandhaltung"][1]) == Decimal("4294.71")
    assert rows["Vermietung Instandhaltung"][3:6] == (4, 2, 0)
    # the filed statement (2050.45) is shown as filed and not added
    assert cents(rows["Vermietung Zinsen"][1]) == Decimal("3184.90")
    assert rows["Vermietung Zinsen"][3:6] == (1, 0, 1)
    assert rows["Handwerker und Haushalt"][2] == "Brutto gesamt, nicht der absetzbare Betrag"
    assert cents(rows["Einnahmen gesamt"][1]) == Decimal("42840.00")
    # 4294.71 + 2303.60 + 3184.90 + 428.40 + 6545.00 + 714.00 + 150.00
    assert cents(rows["Ausgaben gesamt"][1]) == Decimal("17620.61")


def test_rental_sheet_per_property_keeps_purchase_out_of_the_result(config):
    report.write_reports(landlord(), config)
    book = opened(config)
    assert book.active.title == "Vermietung"
    rows = table(book["Vermietung"], "Objekt")
    linde = rows["Lindenstraße 12"]
    assert cents(linde["Einnahmen"]) == Decimal("14400.00")
    assert cents(linde["Instandhaltung"]) == Decimal("1071.00")
    assert cents(linde["Ausgaben gesamt"]) == Decimal("5631.65")
    assert cents(linde["Überschuss"]) == Decimal("8768.35")
    garten = rows["Gartenweg 7"]
    assert cents(garten["Anschaffung"]) == Decimal("6545.00")
    assert cents(garten["Überschuss"]) == Decimal("10924.00")
    assert garten["Belege zu prüfen"] == 1
    assert rows["Noch ohne Objekt"]["Belege zu prüfen"] == 1
    assert rows["Am Markt 3"]["Belege nur abgelegt"] == 1
    total = rows["Alle Objekte"]
    places = [rows[n] for n in (*OPTIONS[model.OBJEKT], "Noch ohne Objekt")]
    for column in ("Einnahmen", "Ausgaben gesamt", "Überschuss", "Anschaffung"):
        assert cents(total[column]) == sum(cents(r[column]) for r in places)


def test_no_rental_sheet_without_rented_properties(config, monkeypatch):
    monkeypatch.setattr(model, "properties", lambda path=None: model.Properties((), ()))
    p = FakePaperless()
    p.add("2025-10-10", "Tierheim", "Spende", Steuerkategorie="Spenden", Brutto="150.00", Prüfstatus=model.HAND)
    report.write_reports(p, config)
    assert opened(config).sheetnames == ["Übersicht", "Belege", "Zu prüfen"]


def test_counted_column_of_the_list_adds_up_to_the_overview(config):
    report.write_reports(landlord(), config)
    book = opened(config)
    listed: dict[str, Decimal] = {}
    for row in book["Belege"].iter_rows(min_row=5, values_only=True):
        if row[9] is not None:
            listed[row[4]] = listed.get(row[4], Decimal(0)) + cents(row[9])
    overview = {r[0]: r[1] for r in book["Übersicht"].iter_rows(min_row=4, values_only=True) if r[0] in listed}
    assert listed and listed == {name: cents(value) for name, value in overview.items()}


def test_list_has_real_values_links_and_no_formulas(config):
    report.write_reports(landlord(), config)
    book = opened(config)
    ws = book["Belege"]
    roof = next(r for r in ws.iter_rows(min_row=5) if r[2].value == "Dachreparatur nach Sturm")
    assert roof[0].value.date() == date(2025, 3, 14)
    assert (roof[0].number_format, roof[8].data_type) == ("DD.MM.YYYY", "n")
    assert roof[11].hyperlink.target == "http://localhost:8010/documents/104/details"
    assert (ws.freeze_panes, ws.auto_filter.ref) == ("A5", f"A4:L{ws.max_row}")
    assert not [c.coordinate for sheet in book for row in sheet.iter_rows() for c in row if c.data_type == "f"]


@pytest.mark.parametrize("text", ["=1+1", "+49 123", "-5", "@SUM(A1)", "#N/A", "a\x0bb"])
def test_text_from_documents_stays_text(config, text):
    p = FakePaperless()
    p.add("2025-01-05", text, text, Steuerkategorie="Spenden", Brutto="1.00", Prüfstatus=model.PRUEFEN,
          Rechnungsnummer=text)  # fmt: skip
    report.write_reports(p, config)
    book = opened(config)
    cells = [*book["Belege"][5][1:4], *next(r for r in book["Zu prüfen"].iter_rows() if r[3].value == "Spenden")[1:3]]
    assert {(c.value, c.data_type) for c in cells} == {(text.replace("\x0b", ""), "s")}


@pytest.mark.parametrize("stored", ["50.00", "-50.00"])
def test_credit_note_reduces_whatever_its_stored_sign(config, stored):
    p = FakePaperless()
    for type, gross in ((model.RECHNUNG, "200.00"), (model.GUTSCHRIFT, stored)):
        p.add("2025-01-05", "Firma", "x", type=type, Steuerkategorie="Werbungskosten", Brutto=gross,
              Prüfstatus=model.AUTO)  # fmt: skip
    rows = records.read(p, config)
    assert [records.signed(r) for r in rows] == [Decimal("200.00"), Decimal("-50.00")]
    assert report.add_up(rows) == Decimal("150.00")


def test_hand_checked_document_never_disappears(config):
    """No year, no property, no amount, or a category that was removed: it must still show up somewhere."""
    p = FakePaperless()
    common = {"Prüfstatus": model.HAND}
    p.add("2024-05-05", "A", "ohne Objekt", Steuerkategorie="Vermietung Zinsen", Brutto="10.00", **common)
    p.add("2024-05-06", "B", "ohne Betrag", Steuerkategorie="Spenden", **common)
    p.add("2024-05-07", "C", "alte Kategorie", Steuerkategorie="Alte Kategorie", Brutto="5.00", **common)
    assert report.write_reports(p, config) == [2024]
    book = opened(config, 2024)
    assert cents(table(book["Vermietung"], "Objekt")["Noch ohne Objekt"]["Zinsen"]) == Decimal("10.00")
    reasons = {r[2]: r[6] for r in book["Zu prüfen"].iter_rows(values_only=True) if r[2]}
    assert "Objekt" in reasons["ohne Objekt"]
    assert "Betrag" in reasons["ohne Betrag"]
    assert "Kategorie" in reasons["alte Kategorie"]


def test_unread_documents_are_not_listed(config):
    p = FakePaperless()
    p.add("2025-05-05", "A", "noch nicht gelesen")
    assert report.write_reports(p, config) == []


def test_written_only_when_something_changed(config):
    p = landlord()
    assert report.write_reports(p, config) == [2025]
    assert report.write_reports(p, config) == []
    p.documents[0]["title"] = "Neuer Titel"
    assert report.write_reports(p, config) == [2025]
    (config.dir("REPORT_DIR") / "Steuer-2025.xlsx").unlink()
    assert report.write_reports(p, config) == [2025]


def test_year_without_documents_shows_no_old_sums(config):
    p = FakePaperless()
    p.add("2024-05-05", "A", "x", Steuerkategorie="Spenden", Brutto="10.00", Prüfstatus=model.AUTO, Steuerjahr=2024)
    report.write_reports(p, config)
    p.documents[0]["custom_fields"][-1]["value"] = 2025
    assert report.write_reports(p, config) == [2024, 2025]
    assert opened(config, 2024)["Belege"].max_row < 6
    assert report.write_reports(p, config) == []


def test_open_file_is_left_alone_and_written_next_time(config, monkeypatch, capsys):
    p = landlord()
    report.write_reports(p, config)
    target = config.dir("REPORT_DIR") / "Steuer-2025.xlsx"
    before = target.read_bytes()
    p.documents[0]["title"] = "Neuer Titel"

    def locked(self, other):
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as m:
        m.setattr(Path, "replace", locked)
        assert report.write_reports(p, config) == []
    assert target.read_bytes() == before
    assert "geöffnet" in capsys.readouterr().out
    assert [f.name for f in target.parent.iterdir()] == [target.name]  # no temporary file left
    assert report.write_reports(p, config) == [2025]


def test_other_write_errors_are_not_hidden(config, monkeypatch):
    def full(self, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(OSError, match="No space"):
        report.write_reports(landlord(), config)


def test_files_left_in_the_drop_folder_are_reported(config, monkeypatch):
    inbox = config.dir("INBOX_DIR")
    (inbox / "a.pdf").write_bytes(b"x")
    (inbox / "desktop.ini").write_bytes(b"x")
    os.utime(inbox / "a.pdf", (0, 0))
    assert report.waiting_files(inbox) == 0  # old file, but it arrived just now
    now = time.time()
    monkeypatch.setattr(report.time, "time", lambda: now + 700)
    assert report.waiting_files(inbox) == 1
    p = landlord()
    assert report.write_reports(p, config) == [2025]
    assert "1 Datei liegt noch im Eingangsordner" in opened(config)["Zu prüfen"]["A4"].value
    (inbox / "a.pdf").unlink()
    assert report.write_reports(p, config) == [2025]


def test_special_categories_exist():
    assert {report.ANSCHAFFUNG, report.HANDWERKER} <= set(model.categories())


def test_state_folder_is_the_same_for_pc_and_container(config, monkeypatch):
    assert records.state_dir(config) == config.data_dir / "worker"
    monkeypatch.setenv("STEUER_IM_CONTAINER", "1")
    assert records.state_dir(config) == config.data_dir


def test_writing_now_waits_for_the_worker(config, monkeypatch, capsys):
    """Both write the same workbook and berichte.json."""
    busy = []

    @contextmanager
    def alone(settings):
        busy.append("start")
        yield
        busy.append("end")

    monkeypatch.setattr(settings, "load", lambda: Settings(config.values | {"WORKER_TOKEN": "t", "PAPERLESS_URL": "x"}))
    monkeypatch.setattr(worker, "alone", alone)
    monkeypatch.setattr(report, "write_reports", lambda *args, **more: busy.append("write") or [2025])
    assert report._run(None) == 0 and busy == ["start", "write", "end"]
    assert "Steuer-2025.xlsx" in capsys.readouterr().out


def test_state_holds_no_document_text(config):
    report.write_reports(landlord(), config)
    state = json.loads((records.state_dir(config) / "berichte.json").read_text("utf-8"))
    assert list(state) == ["2025"] and len(state["2025"]) == 64
