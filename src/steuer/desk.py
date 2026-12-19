"""What the start page shows and changes, without HTTP: sums, open documents and the decisions about them.

It has no data of its own. Sums come from the functions that write the Excel files, and documents from Paperless.
Amounts leave as text like "11757.83", because a float would lose cents.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from . import checks, model, records, report, suggest, worker
from .paperless import Paperless, PaperlessError
from .settings import Settings

# Names the page uses for the fields of a document, besides "type".
FIELDS = {
    "gross": model.BRUTTO,
    "category": model.KATEGORIE,
    "property": model.OBJEKT,
    "year": model.JAHR,
    "net": model.NETTO,
    "vat": model.MWST,
    "number": model.NUMMER,
    "status": model.STATUS,
}
MONEY = ("gross", "net", "vat")
# What a person may do here: decide about an open document, and take the decision back.
STEPS = {
    model.PRUEFEN: (model.HAND, model.ABGELEGT),
    model.HAND: (model.PRUEFEN,),
    model.ABGELEGT: (model.PRUEFEN,),
}
MOST_TEXTS = 200  # documents that are searched for a house that is missing in the list
FROM_LIST = "Bitte etwas aus der Liste wählen."
AMOUNT = re.compile(r"(-?)(\d{1,3}(?:\.\d{3}){1,2}|\d{1,9})(?:,(\d{1,2}))?")


class Conflict(Exception):
    """The document is no longer as the person saw it. `document` is how it is now, None if it is gone."""

    def __init__(self, document: dict[str, Any] | None):
        super().__init__()
        self.document = document


class Invalid(Exception):
    """Something is missing or unclear. `fields` says what, by the name of the field."""

    def __init__(self, fields: dict[str, str]):
        super().__init__()
        self.fields = fields


# numbers -----------------------------------------------------------------------


def numbers(paperless: Paperless, settings: Settings, year: int | None = None) -> dict[str, Any]:
    """All sums of one year, with the open documents at the place where each would count if it were confirmed."""
    rows = records.read(paperless, settings)
    years = sorted({r.year for r in rows}, reverse=True)
    if year not in years:
        year = next((y for y in years if y == date.today().year), years[0] if years else date.today().year)
    own = [r for r in rows if r.year == year]
    income, costs = report.rental_columns()
    parts = report.rental_sums(own, [p.name for p in model.properties().items])
    whole = report.total(parts)
    rental = {c.name for c in model.categories().values() if c.rental}

    open_rows = [r for r in rows if r.status == model.PRUEFEN]
    marks: dict[tuple[str | None, str], list[int]] = {}
    elsewhere = []
    for r in open_rows:
        if r.year == year and r.direction != "neutral":
            place = (r.property or None) if r.category in rental else None
            marks.setdefault((place, r.category), []).append(r.id)
        else:
            elsewhere.append(r.id)

    def row(part: report.PropertySums) -> dict[str, Any]:
        return {
            "property": part.property,
            "amounts": {name: text(part.amounts.get(name, Decimal(0))) for name in (*income, *costs)},
            "surplus": text(part.surplus),
        }

    purchase = [
        {"name": p.property, "amount": text(p.purchase), "open": marks.get((p.property, report.ANSCHAFFUNG), [])}
        for p in parts
    ]
    outside = [
        {"name": c.name, "direction": c.direction, "amount": text(c.amount), "open": marks.get((None, c.name), [])}
        for c in report.category_sums(own)
        if c.name not in rental and c.direction != "neutral" and (c.states[0] or c.states[1])
    ]
    return {
        "year": year,
        "years": years or [year],
        "columns": [{"name": name, "short": report.short(name)} for name in (*income, *costs)],
        "properties": [
            {**row(p), "open": {n: marks[p.property, n] for n in (*income, *costs) if (p.property, n) in marks}}
            for p in parts
        ],
        "total": row(whole),
        "purchase": [p for p in purchase if p["open"] or p["amount"] != text(Decimal(0))],
        "outside": outside,
        "elsewhere": elsewhere,
        "open": len(open_rows),
        "counted": sum(r.counted and r.direction != "neutral" for r in own),
        "documents": len(rows),
    }


def text(amount: Decimal | None) -> str | None:
    return None if amount is None else f"{amount:.2f}"


# open documents ----------------------------------------------------------------


def open_documents(paperless: Paperless, settings: Settings) -> dict[str, Any]:
    """Everything that waits for a person, and what can be chosen for it."""
    senders, types = records.names(paperless, "correspondents/"), records.names(paperless, "document_types/")
    documents = [_shown(paperless, row, senders, types, settings) for row in records.open_rows(paperless)]
    return {
        "documents": documents,
        **_unknown_houses(paperless, documents),
        "categories": [
            {"name": c.name, "rental": c.rental, "counts": c.direction != "neutral"}
            for c in model.categories().values()
            if c.name in paperless.options(model.KATEGORIE)
        ],
        # Without those that were deleted. A document that has one keeps it, and the page shows it there.
        "properties": model.properties().settled(paperless.options(model.OBJEKT)),
        "types": [name for name in model.DOCUMENT_TYPES if name in types.values()],
    }


def _unknown_houses(paperless: Paperless, documents: list[dict]) -> dict[str, Any]:
    """Houses on these documents that are missing in the list, each one once, and the documents that may name one but
    for which nobody can tell while the own address is unknown. `told`: documents that wait for nothing else."""
    # With any category: the reader knows only the houses in the list and may take the bill for a private one.
    rental = {c.name for c in model.categories().values() if c.rental}
    asked = [
        d["id"]
        for d in documents
        if not d["values"]["property"]
        and (d["values"]["category"] in rental or d["values"]["type"] in worker.ABOUT_A_HOUSE)
    ]
    known = model.properties()
    reasons = {d["id"]: d["reason"] for d in documents}
    told: list[int] = []
    found: list[dict[str, Any]] = []
    for row in _texts(paperless, asked[:MOST_TEXTS]):
        hit = suggest.missing_house(row["content"] or "", known)
        if not hit:
            continue
        if reasons[row["id"]] in (checks.NO_HOUSE, worker.missing(hit.address, known)):
            told.append(row["id"])
        same = (f for f in found if checks.same_address(f["address"], hit.address) and f["place"] == hit.place)
        if house := next(same, None):
            house["documents"].append(row["id"])
            continue
        numbers = [{"label": label, "number": number} for label, number in hit.references]
        found.append(
            {
                "address": hit.address,
                "place": hit.place,
                "line": _excerpt(hit),
                "numbers": numbers,
                "documents": [row["id"]],
            }
        )
    if known.own_addresses:
        return {"suggestions": found, "homeless": [], "told": told}
    return {"suggestions": [], "homeless": [number for house in found for number in house["documents"]], "told": told}


def _excerpt(hit: suggest.Suggestion) -> str:
    """The line with the address. Some scans are one single line, then only what stands around it."""
    if len(hit.line) <= 160:
        return hit.line
    at = max(hit.line.find(hit.address.split(" ")[0]), 0)
    start, end = max(at - 60, 0), at + 100
    return "… " * (start > 0) + hit.line[start:end].strip() + " …" * (end < len(hit.line))


def _texts(paperless: Paperless, numbers: list[int]) -> Iterable[dict]:
    if not numbers:
        return ()
    return paperless.all("documents/", id__in=",".join(map(str, numbers)), fields="id,content", ordering="id")


def _shown(paperless: Paperless, row: dict, senders: dict[int, str], types: dict[int, str], settings: Settings) -> dict:
    values = paperless.values(row)
    record = records.of(row, values, senders, types, settings)
    shown = {name: _german(values[field]) for name, field in FIELDS.items()}
    return {
        "id": record.id,
        "title": record.title,
        "sender": record.sender,
        "date": record.date.isoformat(),
        "year": record.year,
        "reason": _reason(row),
        "link": record.link,
        "values": shown | {"type": record.document_type},
    }


def _reason(row: dict) -> str:
    """Why the document waits: the latest note of the worker. There is no field for it."""
    notes = [note for note in row["notes"] if note["note"].startswith(worker.NOTE)]
    if not notes:
        return f"Sie haben diesen Beleg selbst auf „{model.PRUEFEN}“ gestellt."
    latest = max(notes, key=lambda note: note["id"])["note"]
    return latest.removeprefix(worker.NOTE).replace(checks.STATEMENT_HOW, "").strip()


def _german(value: Any) -> str:
    if isinstance(value, Decimal):
        return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))
    return "" if value is None else str(value)


# decisions ---------------------------------------------------------------------


def decide(
    paperless: Paperless, settings: Settings, document_id: int, seen: dict[str, str], status: str, typed: dict[str, str]
) -> dict[str, Any]:
    """Store what a person decided, if the document is still as they saw it. Raises `Conflict` or `Invalid`.

    `seen` and `typed` have the names of `FIELDS` and "type", with the same text as in `open_documents`.
    """
    senders, types = records.names(paperless, "correspondents/"), records.names(paperless, "document_types/")

    def load() -> dict:
        try:
            return paperless.get(f"documents/{document_id}/", fields=f"{records.DOCUMENT_FIELDS},notes")
        except PaperlessError as e:
            if e.status == 404:
                raise Conflict(None) from None
            raise

    row = load()
    before = _shown(paperless, row, senders, types, settings)
    if before["values"] != seen or status not in STEPS.get(seen["status"], ()):
        raise Conflict(before)

    changes, problems = _read(paperless, typed)
    kind = next((number for number, name in types.items() if name == typed["type"]), None)
    if typed["type"] and kind is None:
        problems["type"] = FROM_LIST
    after = records.of(row | {"document_type": kind}, changes, senders, types, settings)
    if status == model.HAND:
        problems = _gaps(after) | problems
    if problems:
        raise Invalid(problems)
    # The read above and the write are separate requests. The second look inside closes all but milliseconds.
    written = paperless.set_values(
        document_id, changes | {model.STATUS: status}, expected=paperless.stored(row), document_type=kind
    )
    if not written:
        raise Conflict(_shown(paperless, load(), senders, types, settings))
    now = _shown(paperless, written, senders, types, settings)
    return {
        "message": _message(after, status),
        "year": after.year,
        "undo": {"seen": now["values"], "status": seen["status"], "values": before["values"]},
    }


def _read(paperless: Paperless, typed: dict[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """The typed text as values for the archive, and what is wrong with it."""
    values: dict[str, Any] = {}
    problems: dict[str, str] = {}
    for name, field in FIELDS.items():
        text = typed[name].strip()
        values[field] = text or None
        if not text:
            continue
        if name in MONEY:
            values[field] = amount(text)
            if values[field] is None:
                problems[name] = "Bitte so schreiben: 1.583,40"
        elif name == "year":
            values[field] = int(text) if re.fullmatch(r"(?:19|20)\d\d", text) else None
            if values[field] is None:
                problems[name] = "Bitte vier Ziffern, zum Beispiel 2025"
        elif model.FIELDS[field] == "select" and text not in paperless.options(field):
            problems[name] = FROM_LIST
    return values, problems


def amount(text: str) -> Decimal | None:
    """German spelling only. What may mean two things, such as 1583.40, is refused instead of guessed."""
    match = AMOUNT.fullmatch(re.sub(r"\s|€|EUR", "", text).replace("−", "-"))
    if not match:
        return None
    sign, whole, cents = match.groups()
    return Decimal(f"{sign}{whole.replace('.', '')}.{(cents or '0'):0<2}")


def _gaps(record: records.Record) -> dict[str, str]:
    """What a document needs before it may count. Without it, it would count at the wrong place."""
    found = {}
    missing = records.missing(record)
    if "Kategorie" in missing:
        found["category"] = "Bitte eine Kategorie wählen."
    if "Objekt" in missing:
        found["property"] = "Bitte die Immobilie wählen, zu der der Beleg gehört."
    # `missing` asks only invoices for the amount. A statement without one would count as 0.
    if "Betrag" in missing or (record.gross is None and record.direction != "neutral"):
        found["gross"] = "Der Betrag fehlt. Ohne ihn würde der Beleg mit 0 Euro zählen."
    return found


def _message(record: records.Record, status: str) -> str:
    who = record.sender or record.title
    if status == model.PRUEFEN:
        return f"{who} steht wieder auf der Liste."
    if status == model.ABGELEGT:
        return f"{who} ist abgelegt und zählt nicht mit."
    if record.direction == "neutral":
        return f"{who} ist geprüft. In dieser Kategorie zählt nichts in eine Summe."
    return f"{who} zählt jetzt mit: {_german(records.signed(record))} € bei {record.property or record.category}."


# pictures ----------------------------------------------------------------------

# Only what a browser draws without running anything in it.
PICTURES = ("application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif")


def picture(paperless: Paperless, document_id: int, small: bool) -> tuple[str, bytes] | None:
    """The document itself, or with `small` its thumbnail, which the archive has for every kind of file."""
    kind, content = paperless.file(f"documents/{document_id}/{'thumb' if small else 'preview'}/")
    return (kind, content) if kind in PICTURES else None
