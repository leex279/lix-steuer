"""Adds rows for checked documents to workbooks the user has connected.

The workbook belongs to the user. Nothing that is already in it may change, so every doubt ends in a refusal with a
reason. Reasons are printed in the worker's log and therefore never contain names or contents of the file.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import sys
import warnings
from collections import Counter
from collections.abc import Callable, Iterator
from copy import copy
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell import Cell
from openpyxl.formula.tokenizer import Token, Tokenizer, TokenizerError
from openpyxl.formula.translate import Translator
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.worksheet.worksheet import Worksheet

from . import model, records, settings
from .backup import MARKER
from .paperless import Paperless
from .records import FileInUse, Record
from .report import DATE, LINK, put
from .settings import Settings, in_container

ID_HEADING = "Beleg-ID"
RECONNECT = "Bitte neu verbinden: uv run steuer excel connect"
FIELDS: dict[str, Callable[[Record], Any]] = {
    "Datum": lambda r: r.date,
    "Absender": lambda r: r.sender,
    "Titel": lambda r: r.title,
    model.NUMMER: lambda r: r.number,
    "Kategorie": lambda r: r.category,
    model.OBJEKT: lambda r: r.property,
    model.JAHR: lambda r: r.year,
    model.NETTO: lambda r: records.signed(r, "net"),
    model.MWST: lambda r: records.signed(r, "vat"),
    model.BRUTTO: lambda r: records.signed(r),
    "Einnahme (brutto)": lambda r: records.signed(r) if r.direction == "einnahme" else None,
    "Ausgabe (brutto)": lambda r: records.signed(r) if r.direction == "ausgabe" else None,
    "Link zum Beleg": lambda r: r.link,
}

# openpyxl writes a workbook anew from what it understood. Only these parts and elements survive that.
KEPT_PARTS = re.compile(
    r"\[Content_Types\]\.xml|_rels/\.rels|docProps/(core|app|custom)\.xml|docProps/thumbnail\.\w+"
    r"|xl/(workbook|styles|sharedStrings|calcChain)\.xml|xl/_rels/workbook\.xml\.rels|xl/theme/[^/]+\.xml"
    r"|xl/worksheets/[^/]+\.xml|xl/worksheets/_rels/[^/]+\.rels|xl/tables/[^/]+\.xml"
    # Lost, but without a loss for the user: settings of one printer (page layout is elsewhere), list of commenters.
    r"|xl/printerSettings/[^/]+|xl/persons/[^/]+",
    re.IGNORECASE,
)
LOST_PARTS = (
    ("vbaProject|macrosheets|vbaData", "Makros"),
    ("pivot", "Pivot-Tabellen"),
    ("slicer|timeline", "Datenschnitte"),
    ("chart", "Diagramme"),
    ("media", "Bilder"),
    ("comments|vmlDrawing", "Notizen oder Kommentare an Zellen"),
    ("externalLinks", "Verknüpfungen zu anderen Dateien"),
    ("connections|queryTables|customXml|xmlMaps|xl/model", "Datenabfragen oder Vorlagen-Daten"),
    ("ctrlProps|activeX|embeddings", "Schaltflächen oder eingebettete Objekte"),
    ("drawings", "Zeichnungen oder Bilder"),
    ("_xmlsignatures", "eine digitale Signatur"),
)
KEPT_ELEMENTS = frozenset(
    ("sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols", "sheetData", "sheetProtection", "scenarios",
     "autoFilter", "mergeCells", "conditionalFormatting", "dataValidations", "hyperlinks", "printOptions",
     "pageMargins", "pageSetup", "headerFooter", "rowBreaks", "colBreaks", "tableParts",
     # Lost, but Excel restores or ignores them: green corner marks, last sort order, Japanese reading aids.
     "ignoredErrors", "sortState", "phoneticPr", "sheetCalcPr",
     "drawing")  # only empty ones get this far
)  # fmt: skip
# There must not be fewer of these after saving.
COMPARED = ("mergeCell", "cfRule", "dataValidation", "hyperlink", "tablePart", "autoFilter", "filterColumn",
            "sheetProtection", "scenario", "pane", "brk")  # fmt: skip
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
TOTALS = re.compile(r"(zwischen|gesamt)?(summen?|betrag|gesamt|total|saldo)[\s:\d]*", re.IGNORECASE)


class Refused(Exception):
    """The workbook stays as it is. The message tells the user why and what to do."""


# reading ---------------------------------------------------------------------


def _read_raw(data: bytes) -> dict[str, tuple[Counter, dict[str, Any]]]:
    """Elements and cell contents per sheet, read without openpyxl, which would hide what it drops itself."""
    result = {}
    with ZipFile(io.BytesIO(data)) as package:

        def tree(name: str) -> ElementTree.Element:
            return ElementTree.fromstring(package.read(name))

        def text(element: ElementTree.Element) -> str:
            return "".join(t.text or "" for t in element.iter(f"{MAIN}t"))

        strings = []
        if "xl/sharedStrings.xml" in package.namelist():
            strings = [text(item) for item in tree("xl/sharedStrings.xml").iter(f"{MAIN}si")]
        targets = {r.get("Id"): r.get("Target", "") for r in tree("xl/_rels/workbook.xml.rels")}
        for sheet in tree("xl/workbook.xml").iter(f"{MAIN}sheet"):
            target = targets[sheet.get(RELATION)]
            root = tree(target[1:] if target.startswith("/") else f"xl/{target}")
            cells: dict[str, Any] = {}
            for cell in root.iter(f"{MAIN}c"):
                kind, value = cell.get("t", "n"), cell.findtext(f"{MAIN}v")
                if cell.find(f"{MAIN}f") is not None:
                    content: Any = "Formel"
                elif kind == "inlineStr":
                    content = text(cell)
                elif value is None:
                    continue
                elif kind == "s":
                    content = strings[int(value)]
                else:
                    content = float(value) if kind == "n" else value
                if content != "":
                    cells[cell.get("r")] = content
            elements = Counter(e.tag.rpartition("}")[2] for e in root.iter())
            elements.update(f"/{child.tag.rpartition('}')[2]}" for child in root)
            result[sheet.get("name")] = (elements, cells)
    return result


def _check_package(data: bytes) -> None:
    """Refuse everything openpyxl would lose, before it is asked to read the file."""
    with ZipFile(io.BytesIO(data)) as package:
        lost = [n for n in package.namelist() if not n.endswith("/") and not KEPT_PARTS.fullmatch(n)]
        # LibreOffice, and Excel after the last picture was deleted, leave an empty drawing behind.
        empty = {n for n in lost if re.fullmatch(r"xl/drawings/[^/]+\.xml", n)
                 and not len(ElementTree.fromstring(package.read(n)))}  # fmt: skip
        lost = [n for n in lost if n not in empty]
    if lost:
        reasons = [next((text for part, text in LOST_PARTS if re.search(part, n, re.I)), None) for n in lost]
        known = ", ".join(dict.fromkeys(r for r in reasons if r)) or "besondere Inhalte der neuesten Excel-Versionen"
        raise Refused(f"Die Datei enthält {known}. Das ginge beim Speichern verloren. Bitte eine Datei ohne verbinden.")
    sheets = _read_raw(data)
    if not sheets:
        raise Refused('Dieses Format geht nicht. Bitte in Excel als "Excel-Arbeitsmappe (.xlsx)" speichern.')
    top = {name[1:] for elements, _ in sheets.values() for name in elements if name.startswith("/")}
    if "extLst" in top:
        raise Refused(
            "Die Datei enthält Sparklines, Datenbalken oder neuere Regeln für Farben und Auswahllisten. "
            "Das ginge beim Speichern verloren. Bitte eine Datei ohne verbinden."
        )
    if top - KEPT_ELEMENTS:
        raise Refused("Ein Tabellenblatt enthält besondere Inhalte, die beim Speichern verloren gingen.")


def load(data: bytes) -> Workbook:
    """The workbook, or a Refused if it would not survive saving."""
    try:
        _check_package(data)
        with warnings.catch_warnings(record=True) as found:
            warnings.simplefilter("always")
            book = load_workbook(io.BytesIO(data), rich_text=True)
    except Refused:
        raise
    except BadZipFile:
        raise Refused("Die Datei ist mit einem Kennwort geschützt, beschädigt oder wird gerade gespeichert.") from None
    except Exception as e:  # openpyxl raises many kinds for files it does not understand
        raise Refused(f"Die Datei lässt sich nicht sicher lesen ({type(e).__name__}).") from None
    # openpyxl warns when it drops something. A missing default style is the one harmless case.
    if any(issubclass(w.category, UserWarning) and "default" not in str(w.message) for w in found):
        raise Refused("Die Datei enthält Inhalte, die beim Speichern verloren gingen.")
    return book


# finding the list ------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    """Where the list is in its sheet."""

    header: int
    columns: dict[int, str]  # column number -> name in FIELDS
    first_column: int
    last_column: int  # without a new Beleg-ID column
    id_column: int
    last: int  # last filled row, the header row if the list is empty


def _heading(value: Any) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def headings(ws: Worksheet, row: int) -> dict[str, int]:
    """Headings that occur once in this row, with their column."""
    names = [(_heading(cell.value), cell.column) for cell in ws[row]]
    count = Counter(name for name, _ in names)
    return {name: column for name, column in names if name and count[name] == 1}


def _ranges(formula: str) -> Iterator[tuple[str, int, int, int, int]]:
    """Every fixed range over several rows: sheet name or "", then first column, first row, last column, last row."""
    try:
        tokens = Tokenizer(formula).items
    except TokenizerError:
        raise Refused("Die Datei enthält eine Formel, die sich nicht sicher lesen lässt.") from None
    for token in tokens:
        if token.type == Token.OPERAND and token.subtype == Token.RANGE:
            sheet, _, cells = token.value.rpartition("!")
            if re.fullmatch(r"\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+", cells):
                left, top, right, bottom = range_boundaries(cells)
                if bottom > top:
                    yield sheet.strip("'").replace("''", "'"), left, top, right, bottom


def _formula(cell: Cell) -> str:
    """The text of a normal or array formula, otherwise an empty string. Text may start with "=" and is no formula."""
    text = getattr(cell.value, "text", cell.value)
    return text if cell.data_type == "f" and isinstance(text, str) else ""


def _is_total(cell: Cell) -> bool:
    formula = _formula(cell)
    return any(_ranges(formula)) if formula else bool(TOTALS.fullmatch(_heading(cell.value)))


def find_place(book: Workbook, connection: dict) -> Place:
    """Find the list by its headings, because the user may have moved columns or rows since connecting."""
    if connection["sheet"] not in book.sheetnames:
        raise Refused(f"Das verbundene Tabellenblatt gibt es nicht mehr. {RECONNECT}")
    ws = book[connection["sheet"]]
    if ws.tables:
        raise Refused(
            'Die Liste ist als "Tabelle" formatiert und lässt sich nicht sicher erweitern. Lösung in Excel: '
            'in die Liste klicken, "Tabellenentwurf", "In Bereich konvertieren", speichern.'
        )
    wanted = connection["columns"]
    for header in range(1, min(ws.max_row, 30) + 1):
        found = headings(ws, header)
        if wanted.keys() <= found.keys():
            break
    else:
        raise Refused(f"Eine verbundene Überschrift fehlt oder kommt doppelt vor. {RECONNECT}")

    used = [cell.column for cell in ws[header] if _heading(cell.value)]
    first, right = min(used), max(used)
    id_column = found.get(ID_HEADING)
    if not id_column:
        if any(_heading(cell.value) == ID_HEADING for cell in ws[header]):
            raise Refused(f'Die Überschrift "{ID_HEADING}" kommt doppelt vor. Bitte eine davon löschen.')
        id_column = right + 1
        if any(ws.cell(row, id_column).value is not None for row in range(header, ws.max_row + 1)):
            raise Refused(f'Rechts neben der Liste muss eine Spalte für "{ID_HEADING}" frei sein.')
    columns = {found[name]: field for name, field in wanted.items()}

    list_columns = range(first, max(right, id_column) + 1)
    rows = range(header + 1, ws.max_row + 1)
    last = max((r for r in rows if any(ws.cell(r, c).value is not None for c in (*columns, id_column))), default=header)
    below = [ws.cell(r, c) for r in range(last + 1, ws.max_row + 1) for c in list_columns]
    own_row = ws.cell(last, id_column).value is not None
    if (
        # Formulas prepared for future rows are fine, everything else below the list is in the way.
        any(cell.value is not None and (not _formula(cell) or _is_total(cell)) for cell in below)
        or (last > header and not own_row and any(_is_total(ws.cell(last, c)) for c in list_columns))
        or any(m.max_row > last and m.min_col <= right and m.max_col >= first for m in ws.merged_cells.ranges)
    ):
        raise Refused(
            "Unter der Liste steht noch etwas, zum Beispiel eine Summe. Neue Zeilen würden darunter landen und in der "
            "Summe fehlen. Bitte in Excel über die Liste verschieben."
        )
    if ws.auto_filter.ref and range_boundaries(ws.auto_filter.ref)[1] != header:
        raise Refused("Der Filter des Tabellenblatts gehört nicht zur verbundenen Liste. Bitte den Filter entfernen.")
    return Place(header, columns, first, right, id_column, last)


def check_ranges(book: Workbook, ws: Worksheet, place: Place, new_last: int) -> None:
    """A sum that ends inside the new rows would be wrong without anybody noticing."""
    formulas = [(sheet, cell.coordinate, cell.row, cell.column, _formula(cell))
                for sheet in book for row in sheet.iter_rows() for cell in row if _formula(cell)]  # fmt: skip
    names = [*book.defined_names.values(), *(n for sheet in book for n in sheet.defined_names.values())]
    formulas += [(None, "", 0, 0, f"={n.value}") for n in names if n.value]
    for sheet, coordinate, row, column, formula in formulas:
        if sheet is ws and place.header < row <= place.last and place.first_column <= column <= place.last_column:
            continue  # part of the list itself, for example a running balance
        for name, left, top, right, bottom in _ranges(formula):
            on_list = name == ws.title or (not name and sheet is ws)
            beside = right < place.first_column or left > place.last_column
            if on_list and not beside and top <= place.last + 1 and place.last <= bottom < new_last:
                where = f"in Zelle {coordinate}" if sheet is ws else "auf einem anderen Blatt oder in einem Namen"
                raise Refused(
                    f"Eine Formel {where} rechnet nur bis Zeile {bottom}. Neue Zeilen würden dort fehlen. "
                    f"Bitte in Excel den Bereich größer machen, zum Beispiel bis Zeile {new_last + 5000}."
                )


# writing ---------------------------------------------------------------------


def _pattern(ws: Worksheet, place: Place, column: int) -> str:
    """The formula of a calculated column, if the last two rows prove that it repeats."""
    if place.last - 1 <= place.header:
        return ""
    upper, lower = ws.cell(place.last - 1, column), ws.cell(place.last, column)
    if not all(cell.data_type == "f" and isinstance(cell.value, str) for cell in (upper, lower)):
        return ""
    repeated = Translator(upper.value, upper.coordinate).translate_formula(lower.coordinate)
    return lower.value if repeated == lower.value else ""


def add_rows(data: bytes, connection: dict, rows: list[Record]) -> tuple[bytes, int]:
    """The workbook with one new row per document that is not in it yet, and the number of new rows."""
    book = load(data)
    place = find_place(book, connection)
    ws = book[connection["sheet"]]
    present = {_heading(ws.cell(r, place.id_column).value).removesuffix(".0") for r in range(1, place.last + 1)}
    rows = [r for r in rows if str(r.id) not in present]
    if not rows:
        return data, 0
    new_last = place.last + len(rows)
    check_ranges(book, ws, place, new_last)

    written = set()
    heading = ws.cell(place.header, place.id_column)
    if heading.value is None:
        heading.value, heading._style = ID_HEADING, copy(ws.cell(place.header, place.last_column)._style)
        written.add(heading.coordinate)
    columns = range(place.first_column, max(place.last_column, place.id_column) + 1)
    patterns = {c: _pattern(ws, place, c) for c in columns if c not in place.columns and c != place.id_column}
    for row, record in enumerate(rows, place.last + 1):
        for column in columns:
            cell, above = ws.cell(row, column), ws.cell(place.last, column)
            if place.last > place.header and cell.value is None and not cell.has_style:
                cell._style = copy(above._style)
            field = place.columns.get(column)
            if column == place.id_column:
                value: Any = record.id
                cell.number_format = "0"
            elif field:
                value = FIELDS[field](record)
            elif patterns[column] and cell.value is None:
                value = None
                cell.value = Translator(patterns[column], above.coordinate).translate_formula(cell.coordinate)
                written.add(cell.coordinate)
            else:
                value = None
            if value in (None, ""):
                continue
            if isinstance(value, date) and not is_date_format(cell.number_format):
                cell.number_format = DATE
            elif isinstance(value, Decimal) and place.last == place.header and cell.number_format == "General":
                cell.number_format = '#,##0.00\\ "€"'
            elif value == record.link:
                cell.hyperlink, cell.font, value = record.link, LINK, "Öffnen"
            put(cell, value)
            written.add(cell.coordinate)
    if ws.auto_filter.ref:
        left, top, right, bottom = range_boundaries(ws.auto_filter.ref)
        right, bottom = max(right, place.id_column), max(bottom, new_last)
        ws.auto_filter.ref = f"{get_column_letter(left)}{top}:{get_column_letter(right)}{bottom}"
    # openpyxl stores no formula results, so Excel has to calculate when it opens the file.
    book.calculation.fullCalcOnLoad = True
    output = io.BytesIO()
    book.save(output)
    verify(data, output.getvalue(), ws.title, written)
    return output.getvalue(), len(rows)


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-12, abs_tol=2e-8)  # openpyxl rounds times to milliseconds
    return a == b


def _look(ws: Worksheet) -> tuple[dict, dict, dict]:
    """Formulas and formats of every cell, column widths and row heights."""
    cells = {
        cell.coordinate: (
            _formula(cell),
            cell.number_format,
            # Some programs write "wrapText=False", openpyxl leaves it out. Both mean the same.
            *(
                repr(s).replace("=False", "=None")
                for s in (cell.font, cell.fill, cell.border, cell.alignment, cell.protection)
            ),  # fmt: skip
        )
        for row in ws.iter_rows()
        for cell in row
        if cell.value is not None or cell.has_style
    }
    # openpyxl gives hidden columns of width zero its standard width of 13. They stay hidden.
    columns = {k: (d.min, d.max, d.width or 13, d.hidden) for k, d in ws.column_dimensions.items()}
    rows = {
        k: (d.height and round(d.height, 4), d.hidden) for k, d in ws.row_dimensions.items() if d.height or d.hidden
    }
    return cells, columns, rows


def verify(before: bytes, after: bytes, sheet: str, written: set[str]) -> None:
    """Open the result again and prove that only the new cells are different."""
    old, new = _read_raw(before), _read_raw(after)
    good = list(old) == list(new)
    for name in old if good else ():
        (elements, cells), (new_elements, new_cells) = old[name], new[name]
        good &= all(new_elements[e] >= elements[e] for e in COMPARED)
        good &= all(ref in new_cells and _same(value, new_cells[ref]) for ref, value in cells.items())
        good &= new_cells.keys() - cells.keys() == (written if name == sheet else set())
    if good:
        for old_sheet, new_sheet in zip(load(before), load(after), strict=True):
            # A prepared empty cell may get a date format together with its first value.
            filled = written if old_sheet.title == sheet else set()
            for old_part, new_part in zip(_look(old_sheet), _look(new_sheet), strict=True):
                good &= all(new_part.get(key) == look for key, look in old_part.items() if key not in filled)
    if not good:
        raise Refused(
            "Beim Speichern hätte sich etwas Vorhandenes verändert, deshalb wurde die Datei nicht angefasst. Manchmal "
            "hilft es, sie in Excel zu öffnen und neu zu speichern. Sonst bitte eine einfachere Liste verbinden."
        )


# connections -----------------------------------------------------------------


def _load_json(path: Path) -> list[dict]:
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def _save_json(path: Path, value: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    records.replace_file(path, json.dumps(value, ensure_ascii=False, indent=1).encode())


def connections_file(current: Settings) -> Path:
    return records.state_dir(current) / "excel-verbindungen.json"


def results_file(current: Settings) -> Path:
    """Written by the worker only. Separate, so that worker and `excel connect` never overwrite each other."""
    return records.state_dir(current) / "excel-stand.json"


def backup_dir(current: Settings) -> Path:
    return current.dir("EXCEL_BACKUP_DIR") if in_container() else current.dir("BACKUP_DIR") / "excel"


def rename_property(current: Settings, old: str, new: str) -> None:
    """Connections name their properties. No lock is needed, because only commands on the PC write this file."""
    connections = _load_json(connections_file(current))
    if any(old in connection["properties"] for connection in connections):
        for connection in connections:
            connection["properties"] = [new if name == old else name for name in connection["properties"]]
        _save_json(connections_file(current), connections)


def matches(record: Record, connection: dict) -> bool:
    """Checked documents that pass the filter of this connection. Empty filters let everything through."""
    categories, properties, year = connection["categories"], connection["properties"], connection["year"]
    return (
        record.counted
        and record.gross is not None
        and (record.category in categories if categories else record.direction != "neutral")
        and (not properties or record.property in properties)
        and (year is None or record.year == year)
    )


def _sync(current: Settings, connection: dict, rows: list[Record]) -> int:
    path = current.dir("EXCEL_DIR") / connection["file"]
    if not path.is_file():
        raise Refused(f"Die verbundene Datei ist nicht mehr an ihrem Platz. {RECONNECT}")
    # The marker files of Excel and LibreOffice: whoever has the file open would overwrite the new rows later.
    if any(path.with_name(name).exists() for name in (f"~${path.name}", f".~lock.{path.name}#")):
        raise FileInUse
    try:
        before = path.read_bytes()
    except PermissionError:
        raise FileInUse from None
    after, count = add_rows(before, connection, rows)
    if not count:
        return 0
    name = connection["file"].replace("/", "_").removesuffix(".xlsx")
    backup = backup_dir(current) / f"{name}_{datetime.now():%Y-%m-%d_%H-%M-%S-%f}.xlsx"
    if not backup.with_name(MARKER).exists():
        raise Refused("Der Sicherungsordner ist nicht erreichbar. Bitte das Laufwerk anschließen und start.cmd öffnen.")
    backup.write_bytes(before)
    try:
        if path.read_bytes() != before:
            raise FileInUse  # saved by the user in the meantime
        records.replace_file(path, after)
    except FileInUse:
        backup.unlink()  # nothing was changed, and the next try makes a new one
        raise
    return count


def sync_rows(paperless: Paperless, settings: Settings) -> int:
    """Add missing rows to every connected workbook. Returns the number of new rows."""
    connections = _load_json(connections_file(settings))
    if not connections or not settings.get("EXCEL_DIR"):
        return 0
    properties, options = model.properties(), paperless.options(model.OBJEKT)
    settled = properties.settled(options)
    # After two names were swapped, each belongs to the other house in the archive until that is brought up to date.
    # Rows are never taken back, so they wait.
    if any(p.name in options and p.name not in settled for p in properties.items):
        print("Excel-Verbindungen warten, bis das Archiv die neuen Namen der Immobilien hat.")
        return 0
    everything = sorted(records.read(paperless, settings), key=lambda r: (r.date, r.id))
    total, results = 0, []
    for number, connection in enumerate(connections, 1):
        count = None
        try:
            count = _sync(settings, connection, [r for r in everything if matches(r, connection)])
            total += count
            result = f"{count} neue Zeilen" if count else "alles eingetragen"
        except FileInUse:
            result = (
                "Die Datei ist gerade geöffnet oder schreibgeschützt, nächster Versuch in einigen Minuten. "
                "Ist sie schon zu, dann einmal in Excel öffnen und wieder schließen."
            )
        except Refused as reason:
            result = str(reason)
        if count != 0:
            print(f"Excel-Verbindung {number}: {result}")
        results.append({"file": connection["file"], "sheet": connection["sheet"], "result": result,
                        "time": f"{datetime.now():%d.%m.%Y %H:%M}"})  # fmt: skip
    _save_json(results_file(settings), results)
    return total


# dialog ----------------------------------------------------------------------

GUESSES = (
    ("Datum", "datum|^tag$"),
    ("Einnahme (brutto)", "einnahme|eingang"),
    ("Ausgabe (brutto)", "ausgabe|kosten"),
    (model.NETTO, "netto"),
    (model.MWST, "mwst|ust|steuer"),
    (model.BRUTTO, "brutto|betrag|preis"),
    (model.NUMMER, "nummer|nr"),
    ("Kategorie", "kategorie|^art$|konto"),
    (model.OBJEKT, "objekt|haus|immobilie|wohnung"),
    (model.JAHR, "jahr"),
    ("Absender", "absender|firma|lieferant|handwerker|empfänger|name"),
    ("Titel", "titel|text|zweck|beschreibung|bezeichnung|leistung|bemerkung"),
    ("Link zum Beleg", "link"),
)


def _ask_number(question: str, lowest: int, highest: int, default: int | None = None) -> int:
    while True:
        answer = input(f"{question}{f' [{default}]' if default is not None else ''}: ").strip()
        if not answer and default is not None:
            return default
        if answer.isdecimal() and lowest <= int(answer) <= highest:
            return int(answer)
        print(f"Bitte eine Zahl von {lowest} bis {highest} eingeben.")


def _show(options: list[str]) -> None:
    print()
    for i, option in enumerate(options, 1):
        print(f"  {i:>2}  {option}")


def _choose(question: str, options: list[str]) -> int:
    """Position of the chosen option."""
    _show(options)
    return _ask_number(question, 1, len(options)) - 1


def _choose_many(question: str, options: list[str]) -> list[str]:
    """Nothing chosen means no restriction."""
    _show(options)
    while True:
        answer = input(f"{question} (mehrere mit Komma, Enter = alle): ").replace(",", " ").split()
        if all(a.isdecimal() and 1 <= int(a) <= len(options) for a in answer):
            return [options[int(a) - 1] for a in answer]
        print(f"Bitte Zahlen von 1 bis {len(options)} eingeben.")


def _on_own_screen() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask_file(folder: Path) -> tuple[str, Workbook]:
    files = sorted(p for p in folder.rglob("*") if p.suffix.lower() in model.SPREADSHEETS and p.name[:2] != "~$")
    if not files:
        raise SystemExit("Im Excel-Ordner liegt keine Excel-Datei. Bitte eine hineinlegen und erneut versuchen.")
    names = [p.relative_to(folder).as_posix() for p in files]
    while True:
        name = names[_choose("Welche Datei soll neue Zeilen bekommen?", names)]
        try:
            if not name.lower().endswith(".xlsx"):
                raise Refused('Nur .xlsx ist möglich. In Excel: "Speichern unter", "Excel-Arbeitsmappe (.xlsx)".')
            return name, load((folder / name).read_bytes())
        except PermissionError:
            print("\nDiese Datei ist gerade gesperrt. Bitte in Excel schließen.")
        except Refused as reason:
            print(f"\nDiese Datei geht nicht. {reason}")


def _ask_header(ws: Worksheet) -> int:
    rows = range(1, min(ws.max_row, 30) + 1)
    guess = max(rows, key=lambda row: (len(headings(ws, row)), -row))  # the first of the fullest rows
    print("\nSo beginnt das Tabellenblatt:")
    for row in rows[: max(8, guess)]:
        print(f"  {row:>2}  {' | '.join(_heading(c.value)[:20] for c in ws[row] if c.value is not None)}")
    while True:
        header = _ask_number("In welcher Zeile stehen die Überschriften?", 1, rows[-1], guess)
        if headings(ws, header):
            return header
        print("In dieser Zeile stehen keine eindeutigen Überschriften.")


def _ask_columns(ws: Worksheet, header: int) -> dict[str, str]:
    fields = list(FIELDS)
    _show(fields)
    print("   0  nichts eintragen\n\nWas soll in welche Spalte? (Enter = Vorschlag)")
    while True:
        columns: dict[str, str] = {}
        for heading in headings(ws, header):
            if heading == ID_HEADING:
                continue
            guess = next((f for f, pattern in GUESSES if re.search(pattern, heading, re.I)), None)
            default = fields.index(guess) + 1 if guess and guess not in columns.values() else 0
            answer = _ask_number(f'  "{heading}"', 0, len(fields), default)
            if answer:
                columns[heading] = fields[answer - 1]
        if columns:
            return columns
        print("Mindestens eine Spalte muss etwas bekommen.")


def _ask_connection(folder: Path) -> dict:
    name, book = _ask_file(folder)
    sheets = [ws.title for ws in book if ws.sheet_state == "visible"]
    ws = book[sheets[_choose("Welches Tabellenblatt?", sheets) if len(sheets) > 1 else 0]]
    columns = _ask_columns(ws, _ask_header(ws))
    categories = _choose_many("Welche Kategorien?", [c for c in model.categories() if c != model.UNKLAR])
    places = [p.name for p in model.properties().items]
    properties = _choose_many("Welche Objekte?", places) if places else []
    year = input("\nNur ein Steuerjahr? (zum Beispiel 2025, Enter = alle): ").strip()
    while year and not re.fullmatch(r"20\d\d", year):
        year = input("Bitte eine Jahreszahl wie 2025 eingeben oder Enter drücken: ").strip()
    connection = {"file": name, "sheet": ws.title, "columns": columns, "categories": categories,
                  "properties": properties, "year": int(year) if year else None}  # fmt: skip
    place = find_place(book, connection)
    check_ranges(book, ws, place, place.last + 1)
    return connection


def _connect(args: argparse.Namespace) -> int:
    if not _on_own_screen():
        print("Dieser Befehl zeigt Namen und Überschriften eigener Dateien. Bitte selbst in einem Terminal ausführen:")
        print("uv run steuer excel connect")
        return 1
    current = settings.load()
    if not current.get("EXCEL_DIR") or not current.dir("EXCEL_DIR").is_dir():
        raise SystemExit(
            "Es ist kein Excel-Ordner eingestellt oder er fehlt. Bitte festlegen und danach start.cmd ausführen:\n"
            'uv run steuer config set EXCEL_DIR "Ordner mit den Excel-Dateien"'
        )
    file = connections_file(current)
    connections = _load_json(file)
    try:
        if connections and _choose("Was möchten Sie tun?", ["eine Liste verbinden oder neu einstellen",
                                                            "eine Verbindung löschen"]):  # fmt: skip
            gone = _choose("Welche Verbindung löschen?", [f"{c['file']}, Blatt {c['sheet']}" for c in connections])
            _save_json(file, connections[:gone] + connections[gone + 1 :])
            print("Gelöscht. Die Excel-Datei bleibt, wie sie ist, und bekommt keine neuen Zeilen mehr.")
            return 0
        new = _ask_connection(current.dir("EXCEL_DIR"))
        print(f'\nDie Liste bekommt rechts eine zusätzliche Spalte "{ID_HEADING}". Daran erkennt das Programm, welche')
        print(
            "Belege schon eingetragen sind. Vorhandene Zeilen werden nie geändert. Vor jeder Änderung wird eine Kopie"
        )
        print("im Sicherungsordner abgelegt.")
        if input("Verbinden? (ja/nein): ").strip().lower() not in ("j", "ja"):
            raise EOFError
    except Refused as reason:
        raise SystemExit(f"\nDiese Liste lässt sich noch nicht verbinden. {reason}") from None
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\nAbgebrochen. Es wurde nichts geändert.") from None
    # One connection per sheet: connecting again replaces the old settings.
    others = [c for c in connections if (c["file"], c["sheet"]) != (new["file"], new["sheet"])]
    _save_json(file, [*others, new])
    print("\nVerbunden. Geprüfte Belege kommen nach ein bis zwei Minuten von selbst in die Liste.")
    print("Das geht nur, wenn die Datei in Excel geschlossen ist.")
    return 0


def _list(args: argparse.Namespace) -> int:
    current = settings.load()
    connections = _load_json(connections_file(current))
    print(f"Verbundene Excel-Listen: {len(connections)}")
    if not connections:
        print("Verbinden mit: uv run steuer excel connect")
    elif not _on_own_screen():
        print("Die Namen werden nur in einem eigenen Terminal gezeigt: uv run steuer excel list")
    else:
        results = {(r["file"], r["sheet"]): r for r in _load_json(results_file(current))}
        for number, c in enumerate(connections, 1):
            print(f"\n{number}  {c['file']}, Blatt {c['sheet']}")
            print(f"   Kategorien: {', '.join(c['categories']) or 'alle'}")
            print(f"   Objekte: {', '.join(c['properties']) or 'alle'}, Steuerjahr: {c['year'] or 'alle'}")
            last = results.get((c["file"], c["sheet"]))
            print(f"   {last['time']}: {last['result']}" if last else "   noch nicht bearbeitet")
    return 0


def register(commands) -> None:
    commands.excel.add_parser("connect", help="eigene Excel-Liste verbinden").set_defaults(run=_connect)
    commands.excel.add_parser("list", help="verbundene Excel-Listen zeigen").set_defaults(run=_list)
