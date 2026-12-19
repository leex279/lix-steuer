"""The yearly overview `Steuer-<Jahr>.xlsx`, rebuilt from Paperless whenever something changed.

All sums are written as numbers, not as formulas. They are added up here to the cent, and a file written by a program
holds no formula results, so previews, the archive and some programs would show empty cells. To trace a sum, filter the
sheet "Belege" by category: the column "Zählt mit" holds exactly the amounts that were added up.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from . import model, records, settings
from .paperless import Paperless
from .records import Record
from .settings import Settings

ANSCHAFFUNG = "Vermietung Anschaffung"
HANDWERKER = "Handwerker und Haushalt"
NOTES = {
    HANDWERKER: "Brutto gesamt, nicht der absetzbare Betrag",
    ANSCHAFFUNG: "wird meist über Jahre abgeschrieben",
}

LAYOUT = 1  # raise after a change to the layout, so that existing files are written again
WAITING_SECONDS = 600
SYSTEM_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}

# Excel shows these codes with the separators of the PC: 1.234,56 € on a German one. Zero becomes a dash.
MONEY = '#,##0.00\\ "€";[Red]\\-#,##0.00\\ "€";"–"'
COUNT = '0;\\-0;"–"'
DATE = "DD.MM.YYYY"

DARK, SOFT, AMBER, GREEN = (PatternFill("solid", start_color=c) for c in ("1F4E5F", "E8EFF2", "FFF1CC", "E3F1E6"))


def _font(**style: Any) -> Font:
    return Font(**{"name": "Calibri", "size": 11} | style)


TITLE, SECTION = (_font(size=size, bold=True, color="1F4E5F") for size in (18, 13))
BOLD, WHITE, GREY = _font(bold=True), _font(bold=True, color="FFFFFF"), _font(color="6B7280")
WARN, LINK = _font(bold=True, color="9A6700"), _font(color="0563C1", underline="single")
LINE = Border(bottom=Side("thin", color="D9E0E3"))
TOTAL = Border(top=Side("medium", color="1F4E5F"))
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
LEFT, RIGHT = (Alignment(horizontal=side, vertical="center", indent=1) for side in ("left", "right"))


def put(cell: Cell, value: Any) -> None:
    """Write a value. Text from documents stays text, even if it looks like a formula."""
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.value = value
        cell.data_type = "s"
        if value.startswith(("=", "+", "-", "@")):
            cell.quotePrefix = True  # stays text when somebody edits the cell in Excel
    else:
        cell.value = value


def add_up(rows: Iterable[Record]) -> Decimal:
    return sum((records.signed(r) or Decimal(0) for r in rows if r.counted), Decimal("0.00"))


def waiting_files(folder: Path) -> int:
    """Files in the drop folder that Paperless did not take within ten minutes."""
    count = 0
    for path in folder.rglob("*"):
        if path.name.lower() in SYSTEM_FILES or path.name.startswith("~$"):
            continue
        try:
            stat = path.stat()
            # A copied file keeps its old modification time; the other time says when it arrived in the folder.
            arrived = max(stat.st_mtime, stat.st_ctime)
            count += path.is_file() and time.time() - arrived > WAITING_SECONDS
        except FileNotFoundError:
            continue  # taken by Paperless at this very moment
    return count


# sums ------------------------------------------------------------------------


@dataclass(frozen=True)
class CategorySums:
    name: str  # empty for documents without a category
    direction: str  # einnahme | ausgabe | neutral
    amount: Decimal
    states: list[int]  # see `_states`


@dataclass(frozen=True)
class PropertySums:
    """What the form Anlage V asks for one property. The purchase is written off over years, so it stands apart."""

    property: str | None  # None: documents that have no property yet
    amounts: dict[str, Decimal]  # by rental category
    income: Decimal
    costs: Decimal
    states: list[int]

    @property
    def surplus(self) -> Decimal:
        return self.income - self.costs

    @property
    def purchase(self) -> Decimal:
        return self.amounts.get(ANSCHAFFUNG, Decimal(0))


def category_sums(rows: list[Record]) -> list[CategorySums]:
    """Every category of income, then of costs, in the order of the configuration. Then what is there of the others."""
    known = model.categories().values()
    names = [(c.name, d) for d in ("einnahme", "ausgabe") for c in known if c.direction == d]
    names += [(name, "neutral") for name in sorted({r.category or "" for r in rows if r.direction == "neutral"})]
    parts = [(name, direction, [r for r in rows if (r.category or "") == name]) for name, direction in names]
    return [CategorySums(name, direction, add_up(own), _states(own)) for name, direction, own in parts]


def rental_columns() -> tuple[list[str], list[str]]:
    """The categories that make up the surplus: income and costs."""
    rental = [c for c in model.categories().values() if c.rental]
    costs = [c.name for c in rental if c.direction == "ausgabe" and c.name != ANSCHAFFUNG]
    return [c.name for c in rental if c.direction == "einnahme"], costs


def rental_sums(rows: list[Record], properties: list[str]) -> list[PropertySums]:
    """One entry per property, in the order of the list. Then those only documents name, then documents without one."""
    names = [c.name for c in model.categories().values() if c.rental]
    rows = [r for r in rows if r.category in names]
    places: list[str | None] = list(dict.fromkeys([*properties, *sorted({r.property for r in rows if r.property})]))
    if any(not r.property for r in rows):
        places.append(None)
    return [_property_sums(place, names, [r for r in rows if (r.property or None) == place]) for place in places]


def _property_sums(place: str | None, names: list[str], rows: list[Record]) -> PropertySums:
    amounts = {name: add_up(r for r in rows if r.category == name) for name in names}
    income, costs = (sum((amounts[n] for n in column), Decimal(0)) for column in rental_columns())
    return PropertySums(place, amounts, income, costs, _states(rows))


def total(parts: list[PropertySums]) -> PropertySums:
    """All properties together."""

    def add(values: Iterable[Decimal]) -> Decimal:
        return sum(values, Decimal(0))

    return PropertySums(
        property=None,
        amounts={name: add(p.amounts[name] for p in parts) for name in (parts[0].amounts if parts else ())},
        income=add(p.income for p in parts),
        costs=add(p.costs for p in parts),
        states=[sum(p.states[i] for p in parts) for i in range(3)],
    )


def _states(rows: list[Record]) -> list[int]:
    """How many documents are in the sums, still to check, only filed."""
    return [sum(r.counted for r in rows), *(sum(r.status == s for r in rows) for s in (model.PRUEFEN, model.ABGELEGT))]


def short(category: str) -> str:
    """The name in a table that is about rental only."""
    return category.removeprefix("Vermietung ")


# sheets ----------------------------------------------------------------------


def _sheet(book: Workbook, name: str, title: str, widths: list[float], now: datetime) -> Worksheet:
    """A new sheet with title and notice. The content starts in row 4."""
    ws = book.create_sheet(name)
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws["A1"], ws["A1"].font = title, TITLE
    ws["A2"] = (
        f"Stand {now:%d.%m.%Y, %H:%M} Uhr. Diese Datei wird automatisch neu erstellt, eigene Notizen gehen verloren."
    )
    ws["A2"].font = GREY
    ws.row_dimensions[1].height = 28
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", ws.PAPERSIZE_A4
    ws.page_setup.fitToHeight = 0  # as many pages as needed, but always the full width
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return ws


def _header(ws: Worksheet, row: int, names: list[str | None], height: float = 24) -> None:
    for column, name in enumerate(names, 1):
        if name is not None:
            cell = ws.cell(row, column, name)
            cell.fill, cell.font, cell.alignment = DARK, WHITE, CENTER
    ws.row_dimensions[row].height = height


def _row(ws: Worksheet, row: int, values: list[Any], formats: list[str | None], height: float = 18) -> None:
    for column, (value, number_format) in enumerate(zip(values, formats, strict=True), 1):
        cell = ws.cell(row, column)
        put(cell, value)
        cell.border = LINE
        cell.alignment = {MONEY: RIGHT, COUNT: CENTER, DATE: CENTER}.get(number_format, LEFT)
        if number_format:
            cell.number_format = number_format
    ws.row_dimensions[row].height = height


def _overview(book: Workbook, name: str, year: int, rows: list[Record], now: datetime) -> None:
    ws = _sheet(book, "Übersicht", f"{name}: Steuerübersicht {year}", [36, 18, 42, 16, 18, 18], now)
    formats = [None, MONEY, None, COUNT, COUNT, COUNT]
    sums = category_sums(rows)
    line = 4
    for title, direction in (("Einnahmen", "einnahme"), ("Ausgaben", "ausgabe")):
        ws.cell(line, 1, title).font = SECTION
        _header(
            ws,
            line + 1,
            ["Kategorie", "Summe brutto", "Hinweis", "Belege in der Summe", "Zu prüfen, nicht enthalten",
             "Nur abgelegt, nicht enthalten"],
            46,
        )  # fmt: skip
        line += 2
        own = [c for c in sums if c.direction == direction]
        for c in own:
            _row(ws, line, [c.name, c.amount, NOTES.get(c.name), *c.states], formats)
            ws.cell(line, 3).font = GREY
            if c.states[1]:
                ws.cell(line, 5).fill = AMBER
            line += 1
        amount, states = sum((c.amount for c in own), Decimal(0)), [sum(c.states[i] for c in own) for i in range(3)]
        _row(ws, line, [f"{title} gesamt", amount, None, *states], formats, 22)
        for cell in ws[line]:
            cell.font, cell.border, cell.fill = BOLD, TOTAL, SOFT
        line += 2

    rest = [c for c in sums if c.direction == "neutral"]
    if rest:
        ws.cell(line, 1, "Ohne Einfluss auf die Summen").font = SECTION
        _header(ws, line + 1, ["Kategorie", "", "", "Geprüft", "Zu prüfen", "Nur abgelegt"], 24)
        line += 2
        for c in rest:
            hint = "" if c.name in model.categories() else "Diese Kategorie steht nicht mehr in kategorien.yaml"
            _row(ws, line, [c.name or "ohne Kategorie", None, hint if c.name else "", *c.states], formats)
            line += 1
    ws.page_setup.fitToHeight = 1
    ws.freeze_panes = "A4"


def _rental(book: Workbook, year: int, rows: list[Record], properties: list[str], now: datetime) -> None:
    """One row per property, as the form Anlage V asks for it."""
    parts = rental_sums(rows, properties)
    if not parts:
        return
    income, costs = rental_columns()
    income_total = ["Einnahmen gesamt"] if len(income) > 1 else []
    heads = ["Objekt", *map(short, income), *income_total, *map(short, costs), "Ausgaben gesamt", "Überschuss", None,
             short(ANSCHAFFUNG), "Belege zu prüfen", "Belege nur abgelegt"]  # fmt: skip
    result, gap, open_count = (heads.index(name) + 1 for name in ("Überschuss", None, "Belege zu prüfen"))
    ws = _sheet(book, "Vermietung", f"Vermietung {year}", [30, *[17] * (gap - 2), 2, 22, 13, 13], now)

    first_cost = 2 + len(income) + len(income_total)
    bands = [(first_cost, result - 1, "Ausgaben"), (gap + 1, gap + 1, "Nicht im Überschuss")]
    if income_total:
        bands.append((2, first_cost - 1, "Einnahmen"))
    for start, end, text in bands:
        cell = ws.cell(4, start, text)
        cell.font, cell.alignment, cell.fill = _font(bold=True, color="1F4E5F"), CENTER, SOFT
        if end > start:
            ws.merge_cells(start_row=4, end_row=4, start_column=start, end_column=end)
    ws.row_dimensions[4].height = 20
    _header(ws, 5, heads, 34)

    def values(own: PropertySums) -> list[Any]:
        return [*(own.amounts[n] for n in income), *([own.income] if income_total else []),
                *(own.amounts[n] for n in costs), own.costs, own.surplus, None, own.purchase,
                *own.states[1:]]  # fmt: skip

    formats = [None, *[MONEY] * gap, COUNT, COUNT]
    line = 6
    for own in parts:
        _row(ws, line, [own.property or "Noch ohne Objekt", *values(own)], formats, 24)
        ws.cell(line, 1).font = BOLD if own.property else WARN
        ws.cell(line, result).font, ws.cell(line, result).fill = BOLD, GREEN
        if ws.cell(line, open_count).value:
            ws.cell(line, open_count).fill = AMBER
        ws.cell(line, gap).border = Border()
        line += 1
    _row(ws, line, ["Alle Objekte", *values(total(parts))], formats, 28)
    for cell in ws[line]:
        if cell.column != gap:
            cell.font, cell.border, cell.fill = BOLD, TOTAL, SOFT
    ws.cell(line, gap).border = Border()

    for i, text in enumerate(
        (
            "Alle Beträge sind brutto. Überschuss = Einnahmen minus Ausgaben, ohne Abschreibung (AfA).",
            "Anschaffung (Kauf, Notar, Grunderwerbsteuer, Einbauküche) zählt nicht in den Überschuss, "
            "weil sie meist über mehrere Jahre abgeschrieben wird.",
            'Belege mit "prüfen" oder "nur abgelegt" sind in keinem Betrag enthalten. Zins- und Jahresabrechnungen '
            'stehen immer erst auf "prüfen". Sie zählen mit, sobald ihr Prüfstatus im Archiv "von Hand geprüft" ist.',
        )
    ):
        ws.cell(line + 2 + i, 1, text).font = GREY
    ws.freeze_panes = "B6"
    ws.print_title_rows = "4:5"


def _documents(book: Workbook, year: int, rows: list[Record], now: datetime) -> None:
    heads = ["Datum", "Absender", "Titel", "Nummer", "Kategorie", "Objekt", "Netto", "MwSt", "Brutto", "Zählt mit",
             "Status", "Beleg"]  # fmt: skip
    ws = _sheet(book, "Belege", f"Belege {year}", [12, 28, 42, 18, 28, 24, 14, 13, 14, 14, 20, 10], now)
    ws["A3"] = 'In den Summen steckt die Spalte "Zählt mit". Gutschriften werden abgezogen.'
    ws["A3"].font = GREY
    ws.row_dimensions[3].height = 20
    _header(ws, 4, heads)
    formats = [DATE, None, None, None, None, None, MONEY, MONEY, MONEY, MONEY, None, None]
    for line, r in enumerate(rows, 5):
        net, vat, gross = (records.signed(r, f) for f in ("net", "vat", "gross"))
        counts = gross if r.counted and r.direction != "neutral" else None
        _row(ws, line, [r.date, r.sender, r.title, r.number, r.category, r.property, net, vat, gross, counts, r.status,
                        "Öffnen"], formats)  # fmt: skip
        ws.cell(line, 10).font = BOLD
        ws.cell(line, 12).hyperlink, ws.cell(line, 12).font = r.link, LINK
        if r.status == model.PRUEFEN:
            ws.cell(line, 11).fill = AMBER
    ws.auto_filter.ref = f"A4:{get_column_letter(len(heads))}{max(4 + len(rows), 5)}"
    ws.freeze_panes = "A5"
    ws.print_title_rows = "4:4"


def _open_cases(book: Workbook, year: int, rows: list[Record], waiting: int, now: datetime) -> None:
    ws = _sheet(book, "Zu prüfen", f"Zu prüfen {year}", [12, 28, 42, 28, 24, 14, 46, 10], now)
    line = 4
    if waiting:
        files = "1 Datei liegt" if waiting == 1 else f"{waiting} Dateien liegen"
        cell = ws.cell(
            line, 1, f"{files} noch im Eingangsordner und wurde{'n' if waiting > 1 else ''} nicht ins Archiv "
            "übernommen. Bitte dort nachsehen: vielleicht beschädigt, mit Kennwort geschützt oder schon im Archiv.",
        )  # fmt: skip
        cell.font, cell.alignment = BOLD, LEFT
        for column in range(1, 9):
            ws.cell(line, column).fill = AMBER
        ws.row_dimensions[line].height = 24
        line += 2
    cases = [r for r in rows if r.status == model.PRUEFEN or (r.counted and records.missing(r))]
    if not cases:
        ws.cell(line, 1, "Zurzeit ist kein Beleg offen.").font = SECTION
        return
    ws.cell(
        line,
        1,
        'So geht es: Beleg öffnen, Angaben berichtigen, "Prüfstatus" auf "von Hand geprüft" stellen und speichern.',
    ).font = GREY
    line += 1
    _header(ws, line, ["Datum", "Absender", "Titel", "Kategorie", "Objekt", "Brutto", "Was ist offen?", "Beleg"])
    ws.freeze_panes = ws.cell(line + 1, 1)
    for r in cases:
        line += 1
        gaps = ", ".join(records.missing(r))
        reason = f"Es fehlt: {gaps}" if gaps else "Bitte Betrag und Angaben mit dem Beleg vergleichen"
        if r.counted:
            reason = f"Zählt schon mit, aber es fehlt: {gaps}"
        _row(ws, line, [r.date, r.sender, r.title, r.category, r.property, records.signed(r), reason, "Öffnen"],
             [DATE, None, None, None, None, MONEY, None, None])  # fmt: skip
        ws.cell(line, 8).hyperlink, ws.cell(line, 8).font = r.link, LINK


def build(name: str, year: int, rows: list[Record], properties: list[str], waiting: int, now: datetime) -> bytes:
    """The finished file for one year."""
    rows = sorted(rows, key=lambda r: (r.date, r.id))
    book = Workbook()
    book.remove(book.active)
    _overview(book, name, year, rows, now)
    _rental(book, year, rows, properties, now)
    _documents(book, year, rows, now)
    _open_cases(book, year, rows, waiting, now)
    book.active = book.sheetnames.index("Vermietung") if "Vermietung" in book.sheetnames else 0
    for ws in book:
        ws.sheet_view.tabSelected = ws is book.active
    book.calculation.fullCalcOnLoad = False  # no formulas: Excel must not ask to save when the file is closed
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def report_path(settings: Settings, year: int) -> Path:
    return settings.dir("REPORT_DIR") / f"Steuer-{year}.xlsx"


def written(settings: Settings) -> dict[int, float]:
    """When the workbook of each year was last written. Nothing if the folder cannot be reached."""
    found = {}
    with suppress(OSError):
        for path in settings.dir("REPORT_DIR").glob("Steuer-*.xlsx"):
            if path.stem[7:].isdecimal():
                found[int(path.stem[7:])] = path.stat().st_mtime
    return found


def write_reports(paperless: Paperless, settings: Settings, force: bool = False) -> list[int]:
    """Write one file per year whose content changed. Returns the years written; an open file waits for next time."""
    rows = records.read(paperless, settings)
    properties = [p.name for p in model.properties().items]
    waiting, name = waiting_files(settings.dir("INBOX_DIR")), settings["APP_NAME"]
    state_file = records.state_dir(settings) / "berichte.json"
    state: dict[str, str] = json.loads(state_file.read_text("utf-8")) if state_file.exists() else {}
    written = []
    # A year that lost its last document stays in the list, otherwise its file would show old sums forever.
    for year in sorted({r.year for r in rows} | {int(y) for y in state}):
        own = [r for r in rows if r.year == year]
        target = report_path(settings, year)
        content = repr((LAYOUT, name, own, model.categories(), properties, waiting))
        fingerprint = hashlib.sha256(content.encode()).hexdigest()
        if not force and target.exists() and state.get(str(year)) == fingerprint:
            continue
        if not own and not target.exists():
            continue
        try:
            records.replace_file(target, build(name, year, own, properties, waiting, datetime.now()))
        except records.FileInUse:
            print(
                f"{target.name} ist gerade geöffnet und wird beim nächsten Mal aktualisiert. Bitte in Excel schließen."
            )
            continue
        written.append(year)
        state[str(year)] = fingerprint
        state_file.parent.mkdir(parents=True, exist_ok=True)
        records.replace_file(state_file, json.dumps(state, indent=1).encode())
    return written


def _run(args: argparse.Namespace) -> int:
    from . import worker

    current = settings.load()
    if not current.get("WORKER_TOKEN"):
        raise SystemExit("Das Archiv ist noch nicht eingerichtet. Bitte zuerst start.cmd ausführen.")
    try:
        with worker.alone(current):  # it writes the same files by itself
            years = write_reports(Paperless(current.paperless_url, current["WORKER_TOKEN"]), current, force=True)
    except httpx.TransportError:
        raise SystemExit("Das Archiv antwortet nicht. Bitte start.cmd ausführen und dann erneut versuchen.") from None
    if not years:
        print("Es wurde keine Übersicht geschrieben.")
        return 1
    print(f"Geschrieben: {', '.join(f'Steuer-{y}.xlsx' for y in years)}. Die Dateien liegen im Ordner für Berichte.")
    return 0


def register(commands) -> None:
    parser = commands.add_parser("excel", help="Excel-Übersicht schreiben, eigene Excel-Dateien verbinden")
    commands.excel = parser.add_subparsers(dest="excel", required=True, metavar="AKTION")
    commands.excel.add_parser("bericht", help="Übersicht pro Steuerjahr jetzt schreiben").set_defaults(run=_run)
