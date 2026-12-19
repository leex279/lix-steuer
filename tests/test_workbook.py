"""The connected workbook belongs to the user: these tests compare it before and after with their own eyes."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table
from test_report import OPTIONS, FakePaperless, config, landlord  # noqa: F401  (config is a fixture)

from steuer import backup, model, records, workbook
from steuer.settings import Settings

COLUMNS = {"Datum": "Datum", "Firma": "Absender", "Wofür": "Titel", "Betrag": "Brutto"}


def lived_in() -> Workbook:
    """A list as a landlord keeps it: title and sum on top, formats, own formulas, rules, names, a second sheet."""
    book = Workbook()
    ws = book.active
    ws.title = "Haus Linde"
    ws["A1"] = "Ausgaben Lindenstraße"
    ws["A1"].font = Font(size=16, bold=True, color="FF7700")
    ws.merge_cells("A1:D1")
    ws["F1"], ws["G1"] = "Summe", "=SUM(D:D)"
    heads = ["Datum", "Firma", "Wofür", "Betrag", "Steuer darin", "Umlage", "Notiz"]
    for column, head in enumerate(heads, 1):
        cell = ws.cell(3, column, head)
        cell.font, cell.fill = Font(bold=True, name="Arial"), PatternFill("solid", start_color="DDEEFF")
        cell.border = Border(bottom=Side("thick", color="112233"))
    data = [
        (date(2025, 1, 7), "Schlüsseldienst", "Türschloss", 89.9, "Müller, EG"),
        (datetime(2025, 1, 9, 13, 45, 12), "Baumarkt", "=kein Rechenwert", 12.345678901, None),
        (date(2025, 2, 1), "Glaserei", "Fenster\nKüche", 301, "  Leerzeichen bleiben  "),
    ]
    for row, (day, firm, what, amount, note) in enumerate(data, 4):
        ws.cell(row, 1, day).number_format = "DD.MM.YY"
        ws.cell(row, 2, firm).alignment = Alignment(wrap_text=True, indent=1)
        ws.cell(row, 3, what).data_type = "s"
        ws.cell(row, 4, amount).number_format = '#,##0.00\\ "€"'
        ws.cell(row, 5, f"=ROUND(D{row}/119*19,2)").number_format = "0.00"
        ws.cell(row, 6, "=IF(D4>100,TRUE,FALSE)" if row == 4 else True)
        ws.cell(row, 7, note).protection = Protection(locked=False)
    bold = InlineFont(b=True, color="FF0000")
    ws["G6"] = CellRichText("bitte ", TextBlock(bold, "sofort"), " zahlen")
    ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 31.5, 44
    ws.column_dimensions.group("I", "K", hidden=True)
    ws.row_dimensions[5].height = 33
    ws.freeze_panes = "A4"
    ws.conditional_formatting.add("D4:D500", CellIsRule(operator="greaterThan", formula=["1000"], font=Font(bold=True)))
    ws.conditional_formatting.add("A4:G500", FormulaRule(formula=["$F4"], fill=PatternFill(bgColor="FFFF00")))
    rule = DataValidation(type="list", formula1='"ja,nein"', allow_blank=True, showErrorMessage=True, error="ja/nein")
    rule.add("F4:F500")
    ws.add_data_validation(rule)
    ws.auto_filter.ref = "A3:G6"
    ws.print_title_rows, ws.print_area = "3:3", "A1:G60"
    ws.page_setup.orientation, ws.oddFooter.center.text = "landscape", "Seite &P"
    ws["B5"].hyperlink = "https://baumarkt.test/"

    other = book.create_sheet("Mieter")
    for line in (["Name", "Miete"], ["EG", 700], ["OG", 650]):
        other.append(line)
    other.add_table(Table(displayName="Mieten", ref="A1:B3"))
    other["D1"] = "=SUM(Mieten[Miete])"
    other["D2"] = "=SUMIFS('Haus Linde'!D4:D900,'Haus Linde'!B4:B900,\"Glaserei\")"
    hidden = book.create_sheet("Versteckt")
    hidden["A1"], hidden.sheet_state = 0.1 + 0.2, "hidden"
    book.defined_names["Steuersatz"] = DefinedName("Steuersatz", attr_text="'Mieter'!$B$2")
    book.properties.creator = "Vermieter"
    return book


def saved(book: Workbook) -> bytes:
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def changed(data: bytes, add: dict[str, str] | None = None, replace: tuple[str, str, str] | None = None) -> bytes:
    """The same package with more parts, or with a text replaced in one part."""
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(result, "w") as new:
        for name in old.namelist():
            content = old.read(name)
            if replace and name == replace[0]:
                assert replace[1].encode() in content
                content = content.replace(replace[1].encode(), replace[2].encode())
            new.writestr(name, content)
        for name, content in (add or {}).items():
            new.writestr(name, content)
    return result.getvalue()


def everything(data: bytes) -> dict[str, dict]:
    """All that matters about every sheet, as plain comparable values."""
    book = load_workbook(io.BytesIO(data), rich_text=True)

    def xml(thing) -> str:
        return ElementTree.tostring(thing.to_tree()).decode()

    result: dict[str, dict] = {
        "book": {
            "sheets": [(ws.title, ws.sheet_state) for ws in book],
            "names": {n: d.attr_text for n, d in book.defined_names.items()},
            "creator": book.properties.creator,
        }
    }
    for ws in book:
        result[ws.title] = {
            "cells": {
                c.coordinate: (
                    repr(c.value), c.data_type, c.number_format, xml(c.font), repr(c.fill), xml(c.border),
                    repr(c.alignment), repr(c.protection), c.hyperlink.target if c.hyperlink else None,
                )
                for row in ws.iter_rows() for c in row if c.value is not None or c.has_style
            },
            "widths": {k: (d.min, d.max, d.width, d.hidden) for k, d in ws.column_dimensions.items()},
            "heights": {k: d.height for k, d in ws.row_dimensions.items() if d.height},
            "merged": sorted(str(m) for m in ws.merged_cells.ranges),
            "rules": [(str(f.sqref), [(r.type, r.operator, r.formula, repr(r.dxf)) for r in f.rules])
                      for f in ws.conditional_formatting],
            "validations": [xml(v) for v in ws.data_validations.dataValidation],
            "tables": {t.name: xml(t) for t in ws.tables.values()},
            "view": (ws.freeze_panes, ws.print_title_rows, ws.print_area, ws.page_setup.orientation,
                     ws.oddFooter.center.text),
        }  # fmt: skip
    return result


def connection(**changes) -> dict:
    return {"file": "Linde.xlsx", "sheet": "Haus Linde", "columns": COLUMNS, "categories": [],
            "properties": ["Lindenstraße 12"], "year": 2025} | changes  # fmt: skip


@pytest.fixture
def connected(config: Settings) -> Settings:  # noqa: F811
    """The lived-in workbook, connected for one property."""
    (config.dir("EXCEL_DIR") / "Linde.xlsx").write_bytes(saved(lived_in()))
    connect(config, connection())
    return config


def connect(settings: Settings, *connections: dict) -> None:
    file = workbook.connections_file(settings)
    file.parent.mkdir(exist_ok=True)
    file.write_text(json.dumps(connections), "utf-8")
    backup.prepare_dir(settings)


def path(settings: Settings) -> Path:
    return settings.dir("EXCEL_DIR") / "Linde.xlsx"


def backups(settings: Settings) -> list[Path]:
    return sorted((settings.dir("BACKUP_DIR") / "excel").glob("*.xlsx"))


def invoice(**values) -> FakePaperless:
    p = FakePaperless()
    p.add("2025-03-01", values.pop("sender", "Firma"), values.pop("title", "Titel"),
          **({"Steuerkategorie": "Vermietung Instandhaltung", "Objekt": "Lindenstraße 12", "Brutto": "10.00",
              "Prüfstatus": model.AUTO} | values))  # fmt: skip
    return p


def test_everything_that_was_there_stays(connected):
    before = everything(path(connected).read_bytes())
    count = workbook.sync_rows(landlord(), connected)
    after = everything(path(connected).read_bytes())
    # checked documents of this property: rent, roof, credit note, property tax, water, interest
    assert count == 6
    assert after["book"] == before["book"]
    assert after["Mieter"] == before["Mieter"] and after["Versteckt"] == before["Versteckt"]
    old, new = before["Haus Linde"], after["Haus Linde"]
    assert {k: v for k, v in new.items() if k != "cells"} == {k: v for k, v in old.items() if k != "cells"}
    assert {ref: new["cells"][ref] for ref in old["cells"]} == old["cells"]
    added = new["cells"].keys() - old["cells"].keys()
    assert {int("".join(filter(str.isdigit, ref))) for ref in added - {"H3"}} == set(range(7, 13))


def test_new_rows_are_correct_and_look_like_the_row_above(connected):
    workbook.sync_rows(landlord(), connected)
    ws = load_workbook(path(connected))["Haus Linde"]
    assert ws["H3"].value == "Beleg-ID"
    rows = {r[2].value: r for r in ws.iter_rows(min_row=7, max_row=12)}
    roof, credit = rows["Dachreparatur nach Sturm"], rows["Gutschrift Dachziegel"]
    assert [c.value for c in roof[:5]] == [
        datetime(2025, 3, 14), "Dachdeckerei Muster GmbH", "Dachreparatur nach Sturm", 1190,
        f"=ROUND(D{roof[0].row}/119*19,2)",
    ]  # fmt: skip
    assert (roof[0].number_format, roof[3].number_format) == ("DD.MM.YY", '#,##0.00\\ "€"')
    assert credit[3].value == -119
    assert roof[5].value is None and roof[6].value is None  # columns nobody connected
    assert roof[7].value == 104
    assert ws.auto_filter.ref == "A3:H12"  # sorting must move the number together with its row


def test_excel_calculates_when_the_file_is_opened(connected):
    """The result of a formula is not stored, and Excel itself does not ask for a new calculation."""
    data = changed(
        path(connected).read_bytes(), replace=("xl/workbook.xml", ' fullCalcOnLoad="1"', ' fullCalcOnLoad="0"')
    )
    path(connected).write_bytes(data)
    workbook.sync_rows(landlord(), connected)
    assert load_workbook(path(connected)).calculation.fullCalcOnLoad


def test_second_run_changes_nothing(connected):
    p = landlord()
    workbook.sync_rows(p, connected)
    once = path(connected).read_bytes()
    assert workbook.sync_rows(p, connected) == 0
    assert path(connected).read_bytes() == once
    assert len(backups(connected)) == 1


def test_backup_is_the_untouched_original(connected):
    original = path(connected).read_bytes()
    workbook.sync_rows(landlord(), connected)
    assert [b.read_bytes() for b in backups(connected)] == [original]


@pytest.mark.parametrize("status", [model.PRUEFEN, model.ABGELEGT])
def test_unchecked_documents_get_no_row(connected, status):
    assert workbook.sync_rows(invoice(Prüfstatus=status), connected) == 0
    assert backups(connected) == []


@pytest.mark.parametrize(
    ("filter", "expected"),
    [
        ({"properties": []}, 19),
        ({"properties": ["Am Markt 3"]}, 4),
        ({"properties": [], "categories": ["Spenden"]}, 1),
        ({"properties": [], "categories": ["Nicht steuerrelevant"]}, 1),
        ({"properties": [], "year": 2024}, 0),
    ],
)
def test_filter(connected, filter, expected):
    connect(connected, connection(**filter))
    assert workbook.sync_rows(landlord(), connected) == expected


def test_income_and_expense_columns(connected):
    connect(connected, connection(columns={"Betrag": "Einnahme (brutto)", "Steuer darin": "Ausgabe (brutto)"}))
    workbook.sync_rows(landlord(), connected)
    ws = load_workbook(path(connected))["Haus Linde"]
    amounts = [(r[3], r[4]) for r in ws.iter_rows(min_row=7, values_only=True)]
    assert (14400, None) in amounts and (None, 1190) in amounts


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1", "@A1"])
def test_text_from_documents_never_becomes_a_formula(connected, text):
    assert workbook.sync_rows(invoice(title=text, sender=text), connected) == 1
    ws = load_workbook(path(connected))["Haus Linde"]
    assert [(c.value, c.data_type) for c in ws[7][1:3]] == [(text, "s")] * 2


@pytest.mark.parametrize("text", ['="offen', "=SUM(D4:D6)"])
@pytest.mark.parametrize("place", ["I1", "C6", "Mieter"])
def test_text_of_the_user_that_looks_like_a_formula_is_no_obstacle(connected, text, place):
    book = lived_in()
    cell = book["Mieter"]["F1"] if place == "Mieter" else book["Haus Linde"][place]
    cell.value, cell.data_type = text, "s"
    book.save(path(connected))
    assert workbook.sync_rows(invoice(), connected) == 1


def test_formula_nobody_can_read_is_refused_and_the_others_go_on(connected, capsys):
    book = lived_in()
    book["Mieter"]["F1"] = '="offen'
    (connected.dir("EXCEL_DIR") / "Kaputt.xlsx").write_bytes(saved(book))
    connect(connected, connection(file="Kaputt.xlsx"), connection())
    assert workbook.sync_rows(invoice(), connected) == 1
    assert "Formel, die sich nicht sicher lesen" in capsys.readouterr().out


def test_columns_are_found_by_heading_after_the_user_moved_them(connected):
    book = Workbook()
    ws = book.active
    ws.title = "Haus Linde"
    ws["B5"], ws["C5"], ws["D5"], ws["E5"] = "Betrag", "Wofür", "Firma", "Datum"
    book.save(path(connected))
    workbook.sync_rows(invoice(), connected)
    ws = load_workbook(path(connected))["Haus Linde"]
    assert [c.value for c in ws[6]][1:] == [10, "Titel", "Firma", datetime(2025, 3, 1), 100]
    assert (ws["E6"].number_format, ws["B6"].number_format) == ("DD.MM.YYYY", '#,##0.00\\ "€"')


def test_formulas_prepared_for_empty_rows_are_used(connected):
    book = lived_in()
    ws = book["Haus Linde"]
    for row in range(7, 20):
        ws.cell(row, 5, f"=D{row}*2")
    book.save(path(connected))
    workbook.sync_rows(invoice(), connected)
    ws = load_workbook(path(connected))["Haus Linde"]
    assert (ws["A7"].value, ws["E7"].value, ws["E8"].value) == (datetime(2025, 3, 1), "=D7*2", "=D8*2")


def test_sum_across_one_row_is_not_a_total(connected):
    book = lived_in()
    book["Haus Linde"]["F6"] = "=SUM(D6:E6)"
    book.save(path(connected))
    assert workbook.sync_rows(invoice(), connected) == 1


def test_frames_drawn_for_empty_rows_stay(connected):
    book = lived_in()
    frame = Border(left=Side("thin"), right=Side("thin"))
    for row in range(7, 20):
        for column in range(1, 9):
            book["Haus Linde"].cell(row, column).border = frame
    book.save(path(connected))
    assert workbook.sync_rows(invoice(), connected) == 1
    ws = load_workbook(path(connected))["Haus Linde"]
    assert (ws["A7"].number_format, ws["A7"].border.left.style, ws["A19"].border.left.style) == (
        "DD.MM.YYYY", "thin", "thin")  # fmt: skip


# refusals --------------------------------------------------------------------


def total_below(book: Workbook) -> None:
    book["Haus Linde"]["A8"], book["Haus Linde"]["D8"] = "Summe", "=SUM(D4:D6)"


def total_below_in_other_column(book: Workbook) -> None:
    book["Haus Linde"]["E9"] = "=SUM(E4:E6)"


def note_below(book: Workbook) -> None:
    book["Haus Linde"]["G9"] = "Bitte noch ablegen"


def list_as_table(book: Workbook) -> None:
    ws = book["Haus Linde"]
    ws.auto_filter.ref = None
    ws.add_table(Table(displayName="Liste", ref="A3:G6"))


def sum_ends_at_the_list(book: Workbook) -> None:
    book["Haus Linde"]["G1"] = "=SUM(D4:D6)"


def sum_on_other_sheet_ends_soon(book: Workbook) -> None:
    book["Mieter"]["D2"] = "=SUM('Haus Linde'!$D$4:$D$6)"


def name_ends_at_the_list(book: Workbook) -> None:
    book.defined_names["Betraege"] = DefinedName("Betraege", attr_text="'Haus Linde'!$D$4:$D$6")


def no_free_column(book: Workbook) -> None:
    book["Haus Linde"]["H5"] = "Nebenrechnung"


def heading_twice(book: Workbook) -> None:
    book["Haus Linde"]["G3"] = "Betrag"


def sheet_renamed(book: Workbook) -> None:
    book["Haus Linde"].title = "Anders"


def with_chart(book: Workbook) -> None:
    chart = BarChart()
    chart.add_data(Reference(book["Mieter"], min_col=2, min_row=1, max_row=3))
    book["Mieter"].add_chart(chart, "F1")


def with_note_on_a_cell(book: Workbook) -> None:
    book["Mieter"]["A1"].comment = Comment("wichtig", "ich")


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (total_below, "Unter der Liste"),
        (total_below_in_other_column, "Unter der Liste"),
        (note_below, "Unter der Liste"),
        (list_as_table, "In Bereich konvertieren"),
        (sum_ends_at_the_list, "in Zelle G1 rechnet nur bis Zeile 6"),
        (sum_on_other_sheet_ends_soon, "rechnet nur bis Zeile 6"),
        (name_ends_at_the_list, "rechnet nur bis Zeile 6"),
        (no_free_column, "Rechts neben der Liste"),
        (heading_twice, "Überschrift fehlt oder kommt doppelt"),
        (sheet_renamed, "Tabellenblatt gibt es nicht mehr"),
        (with_chart, "Diagramme"),
        (with_note_on_a_cell, "Notizen oder Kommentare"),
    ],
)
def test_refused_with_reason_and_untouched(connected, capsys, spoil, reason):
    book = lived_in()
    spoil(book)
    assert_refused(connected, saved(book), reason, capsys)


SHEET = "xl/worksheets/sheet1.xml"


@pytest.mark.parametrize(
    ("add", "replace", "reason"),
    [
        ({"xl/vbaProject.bin": "x"}, None, "Makros"),
        ({"xl/pivotTables/pivotTable1.xml": "<x/>"}, None, "Pivot"),
        ({"xl/slicers/slicer1.xml": "<x/>"}, None, "Datenschnitte"),
        ({"xl/media/image1.png": "x"}, None, "Bilder"),
        ({"xl/drawings/drawing1.xml": "<wsDr><oneCellAnchor/></wsDr>"}, None, "Zeichnungen"),
        ({"xl/threadedComments/threadedComment1.xml": "<x/>"}, None, "Kommentare"),
        ({"xl/externalLinks/externalLink1.xml": "<x/>"}, None, "Verknüpfungen"),
        ({"xl/metadata.xml": "<x/>"}, None, "neuesten Excel-Versionen"),
        (None, (SHEET, "</worksheet>", '<extLst><ext uri="{x}"/></extLst></worksheet>'), "Sparklines"),
        (None, (SHEET, "<sheetData>", "<oleObjects/><sheetData>"), "besondere Inhalte"),
        # a huge number shown as a date: openpyxl would replace it by an error value
        # openpyxl drops this without a word, only the comparison after saving notices it
        (None, (SHEET, "<autoFilter", '<sheetProtection objects="1"/><autoFilter'), "etwas Vorhandenes verändert"),
        (None, (SHEET, "<v>45664</v>", "<v>99999999</v>"), "verloren gingen"),
    ],
)
def test_contents_that_would_be_lost_are_refused(connected, capsys, add, replace, reason):
    assert_refused(connected, changed(saved(lived_in()), add, replace), reason, capsys)


def test_password_or_broken_file_is_refused(connected, capsys):
    assert_refused(connected, b"\xd0\xcf\x11\xe0 encrypted", "Kennwort", capsys)


def assert_refused(settings: Settings, data: bytes, reason: str, capsys) -> None:
    path(settings).write_bytes(data)
    assert workbook.sync_rows(landlord(), settings) == 0
    assert path(settings).read_bytes() == data
    assert backups(settings) == []
    output = capsys.readouterr().out
    assert reason in output
    assert not any(secret in output for secret in ("Linde", "Betrag ", "Dachdeckerei"))


def test_printer_settings_do_not_stop_the_list(connected):
    """Every workbook that was ever printed has them. The result must not point to the dropped part."""
    data = changed(saved(lived_in()), {"xl/printerSettings/printerSettings1.bin": "x"},
                   (SHEET, "<pageSetup ", '<pageSetup xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                    'relationships" r:id="rId9" '))  # fmt: skip
    path(connected).write_bytes(data)
    assert workbook.sync_rows(landlord(), connected) == 6
    with zipfile.ZipFile(path(connected)) as package:
        assert b"rId9" not in package.read(SHEET)


def test_verify_notices_every_kind_of_change():
    before = saved(lived_in())
    workbook.verify(before, before, "Haus Linde", set())

    def value(ws):
        ws["D4"] = 89.91

    def formula(ws):
        ws["E4"] = "=1"

    def number_format(ws):
        ws["A4"].number_format = "0"

    def color(ws):
        ws["A3"].fill = PatternFill()

    def width(ws):
        ws.column_dimensions["B"].width = 10

    def merged(ws):
        ws.unmerge_cells("A1:D1")

    def rules(ws):
        ws.data_validations.dataValidation.clear()

    def additional(ws):
        ws["Z99"] = 1

    for change in (value, formula, number_format, color, width, merged, rules, additional):
        book = lived_in()
        change(book["Haus Linde"])
        with pytest.raises(workbook.Refused):
            workbook.verify(before, saved(book), "Haus Linde", set())


# open files ------------------------------------------------------------------


@pytest.mark.parametrize("marker", ["~$Linde.xlsx", ".~lock.Linde.xlsx#"])
def test_file_open_in_excel_or_libreoffice_waits(connected, marker):
    before = path(connected).read_bytes()
    (path(connected).parent / marker).write_bytes(b"x")
    assert workbook.sync_rows(landlord(), connected) == 0
    assert (path(connected).read_bytes(), backups(connected)) == (before, [])
    (path(connected).parent / marker).unlink()
    assert workbook.sync_rows(landlord(), connected) == 6


def test_locked_file_is_left_alone_and_gets_its_rows_later(connected, monkeypatch, capsys):
    before = path(connected).read_bytes()
    replace = Path.replace

    def locked(self, target):
        if target == path(connected):
            raise PermissionError(13, "Permission denied")
        return replace(self, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "replace", locked)
        assert workbook.sync_rows(landlord(), connected) == 0
    assert "geöffnet" in capsys.readouterr().out
    assert (path(connected).read_bytes(), backups(connected)) == (before, [])
    assert [f.name for f in path(connected).parent.iterdir()] == ["Linde.xlsx"]
    assert workbook.sync_rows(landlord(), connected) == 6


def test_changes_the_user_saves_in_the_meantime_win(connected, monkeypatch):
    add_rows = workbook.add_rows
    book = lived_in()
    book["Haus Linde"]["B4"] = "vom Nutzer geändert"
    newer = saved(book)

    def slow(*args):
        result = add_rows(*args)
        path(connected).write_bytes(newer)
        return result

    monkeypatch.setattr(workbook, "add_rows", slow)
    assert workbook.sync_rows(landlord(), connected) == 0
    assert path(connected).read_bytes() == newer


def test_one_bad_connection_does_not_stop_the_others(connected, capsys):
    connect(connected, connection(file="weg.xlsx"), connection())
    assert workbook.sync_rows(landlord(), connected) == 6
    output = capsys.readouterr().out
    assert "Excel-Verbindung 1: Die verbundene Datei ist nicht mehr an ihrem Platz" in output
    assert "Excel-Verbindung 2: 6 neue Zeilen" in output


def test_without_the_backup_drive_nothing_is_written(connected, capsys):
    """Docker shows an empty folder of its own when the drive is missing. A copy there would be lost."""
    folder = connected.dir("BACKUP_DIR") / "excel"
    (folder / backup.MARKER).unlink()
    before = path(connected).read_bytes()
    assert workbook.sync_rows(landlord(), connected) == 0
    assert "Sicherungsordner ist nicht erreichbar" in capsys.readouterr().out
    assert path(connected).read_bytes() == before and not list(folder.iterdir())
    backup.prepare_dir(connected)
    assert workbook.sync_rows(landlord(), connected) == 6


def test_folders_inside_the_container(connected, monkeypatch, tmp_path):
    """The container sees other paths, and the mapping made on the PC must still fit."""
    monkeypatch.setenv("STEUER_IM_CONTAINER", "1")
    inside = Settings(
        connected.values
        | {"DATA_DIR": str(connected.data_dir / "worker"), "EXCEL_BACKUP_DIR": str(tmp_path / "sicherung" / "excel")}
    )
    assert workbook.sync_rows(landlord(), inside) == 6
    assert len(backups(connected)) == 1


# dialog ----------------------------------------------------------------------


@pytest.fixture
def answers(config, monkeypatch):  # noqa: F811
    """Answer the questions of `excel connect` in order."""
    backup.prepare_dir(config)
    monkeypatch.setattr(workbook.settings, "load", lambda: config)
    monkeypatch.setattr(workbook, "_on_own_screen", lambda: True)

    def prepare(*texts: str) -> None:
        waiting = iter(texts)
        monkeypatch.setattr("builtins.input", lambda question="": next(waiting))

    return prepare


def test_connect_and_first_rows(config, answers):  # noqa: F811
    path(config).write_bytes(saved(lived_in()))
    # file, sheet, heading row (suggested), the seven columns, categories, properties, year, confirmation
    answers("1", "1", "", "", "", "3", "", "0", "0", "", "", "1", "2025", "ja")
    assert workbook._connect(None) == 0
    (stored,) = json.loads(workbook.connections_file(config).read_text("utf-8"))
    assert stored == connection()
    assert workbook.sync_rows(landlord(), config) == 6


def test_declined_dialog_changes_nothing(config, answers):  # noqa: F811
    path(config).write_bytes(saved(lived_in()))
    answers("1", "1", "", "", "", "3", "", "0", "0", "", "", "", "", "nein")
    with pytest.raises(SystemExit, match="nichts geändert"):
        workbook._connect(None)
    assert not workbook.connections_file(config).exists()


def test_connection_can_be_deleted(connected, answers):
    answers("2", "1")
    assert workbook._connect(None) == 0
    assert workbook.sync_rows(landlord(), connected) == 0


def test_names_are_shown_on_the_own_screen_only(connected, monkeypatch, capsys):
    monkeypatch.setattr(workbook.settings, "load", lambda: connected)
    monkeypatch.setattr(workbook, "_on_own_screen", lambda: False)
    workbook._list(None)
    assert workbook._connect(None) == 1
    output = capsys.readouterr().out
    assert "Verbundene Excel-Listen: 1" in output and "Linde" not in output
    monkeypatch.setattr(workbook, "_on_own_screen", lambda: True)
    workbook._list(None)
    assert "Linde.xlsx, Blatt Haus Linde" in capsys.readouterr().out


def test_renamed_property_stays_connected_and_gets_no_second_row(connected, monkeypatch):
    others = [connection(file="Markt.xlsx", properties=["Am Markt 3"]), connection(file="Alle.xlsx", properties=[])]
    connect(connected, connection(), *others)
    assert workbook.sync_rows(landlord(), connected) == 6
    before = path(connected).read_bytes()

    workbook.rename_property(connected, "Lindenstraße 12", "Haus am Park")
    stored = json.loads(workbook.connections_file(connected).read_text("utf-8"))
    assert stored == [connection(properties=["Haus am Park"]), *others]
    monkeypatch.setitem(OPTIONS, model.OBJEKT, ["Haus am Park", *OPTIONS[model.OBJEKT][1:]])
    archive = landlord()
    assert workbook.sync_rows(archive, connected) == 0
    assert path(connected).read_bytes() == before
    archive.add("2025-12-31", "Firma", "Titel", Steuerkategorie="Vermietung Instandhaltung", Objekt="Haus am Park",
                Brutto="10.00", Steuerjahr=2025, Prüfstatus=model.AUTO)  # fmt: skip
    assert workbook.sync_rows(archive, connected) == 1


def test_rows_wait_while_a_name_still_belongs_to_another_house_in_the_archive(connected, monkeypatch, capsys):
    """Two names were swapped and the archive does not know it yet. A row of the other house would stay for ever."""
    linde, markt, *others = model.properties().items
    ids = landlord().options(model.OBJEKT)
    swapped = (
        replace(linde, name=markt.name, option=ids[linde.name]),
        replace(markt, name=linde.name, option=ids[markt.name]),
        *others,
    )
    monkeypatch.setattr(model, "properties", lambda path=None: model.Properties((), swapped))
    for old, new in ((linde.name, "x"), (markt.name, linde.name), ("x", markt.name)):
        workbook.rename_property(connected, old, new)
    before = path(connected).read_bytes()
    assert workbook.sync_rows(landlord(), connected) == 0
    assert path(connected).read_bytes() == before
    output = capsys.readouterr().out
    assert "warten" in output and linde.name not in output and markt.name not in output

    monkeypatch.setitem(OPTIONS, model.OBJEKT, [markt.name, linde.name, *OPTIONS[model.OBJEKT][2:]])
    assert workbook.sync_rows(landlord(), connected) == 6, "all of the same house, under its new name"


def test_a_new_property_or_name_does_not_hold_up_the_rows(connected, monkeypatch):
    new = model.Property("Rosenweg 3", ("Rosenweg 3",), "", ())
    *others, hafen = model.properties().items
    renamed = replace(hafen, name="Haus am Hafen", option=landlord().options(model.OBJEKT)[hafen.name])
    monkeypatch.setattr(model, "properties", lambda path=None: model.Properties((), (*others, renamed, new)))
    assert workbook.sync_rows(landlord(), connected) == 6


def test_new_name_without_connected_workbooks_writes_nothing(config):  # noqa: F811
    workbook.rename_property(config, "Lindenstraße 12", "Haus am Park")
    assert not workbook.connections_file(config).exists()


def test_amounts_survive_to_the_cent(connected):
    workbook.sync_rows(landlord(), connected)
    ws = load_workbook(path(connected))["Haus Linde"]
    written = sum(Decimal(str(r[3])) for r in ws.iter_rows(min_row=7, values_only=True))
    wanted = [r for r in records.read(landlord(), connected) if r.counted and r.property == "Lindenstraße 12"]
    assert written == sum(records.signed(r) for r in wanted)
