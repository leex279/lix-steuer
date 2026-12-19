"""What the two Excel modules share: the checked documents as plain records, and safe file replacement."""

from __future__ import annotations

import errno
import json
import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import model
from .paperless import Paperless
from .settings import Settings, in_container

# Leaving out `content` keeps the answer small: a full year of documents is many megabytes of text.
# Paperless dates old Word files without a date 1601 or 1970. They must not create an overview for that year.
FIRST_YEAR = 1990
DOCUMENT_FIELDS = "id,title,created,added,correspondent,document_type,custom_fields"

# How "another program has this file open" arrives. Windows and its folders inside Linux report EACCES (measured with
# a file locked the way Excel does it); the other codes are what file sharing layers may use for the same thing.
IN_USE = frozenset({errno.EACCES, errno.EPERM, errno.EBUSY, errno.ETXTBSY})


class FileInUse(Exception):
    """The target is open in another program or write-protected. Try again later."""


@dataclass(frozen=True)
class Record:
    id: int
    year: int
    category: str | None
    property: str | None
    direction: str  # einnahme | ausgabe | neutral
    sender: str
    title: str
    date: date
    number: str
    gross: Decimal | None
    net: Decimal | None
    vat: Decimal | None
    status: str
    document_type: str
    link: str

    @property
    def counted(self) -> bool:
        return self.status in model.COUNTED


def read(paperless: Paperless, settings: Settings) -> list[Record]:
    """All documents the worker has finished. Without a Prüfstatus there is no tax data yet."""
    senders, types = names(paperless, "correspondents/"), names(paperless, "document_types/")
    result = []
    # A fixed order keeps the pages stable when a document arrives in between. Large pages, because each one costs
    # Paperless the same start: 3,000 documents take about 3 seconds instead of 5 (measured).
    for document in paperless.all("documents/", page_size=1000, fields=DOCUMENT_FIELDS, ordering="id"):
        values = paperless.values(document)
        if values[model.STATUS]:
            result.append(of(document, values, senders, types, settings))
    return result


def names(paperless: Paperless, path: str, **params: str) -> dict[int, str]:
    return {x["id"]: x["name"] for x in paperless.all(path, **params)}


def of(
    document: dict, values: dict[str, Any], senders: dict[int, str], types: dict[int, str], settings: Settings
) -> Record:
    """The record of one document with these values of its fields."""
    created = date.fromisoformat(document["created"][:10])
    category = model.categories().get(values[model.KATEGORIE])
    return Record(
        id=document["id"],
        # A person may set the state and forget the year. The document must not disappear because of that.
        year=values[model.JAHR] or (created.year if created.year >= FIRST_YEAR else int(document["added"][:4])),
        category=values[model.KATEGORIE],
        property=values[model.OBJEKT],
        direction=category.direction if category else "neutral",
        sender=senders.get(document["correspondent"], ""),
        title=document["title"],
        date=created,
        number=values[model.NUMMER] or "",
        gross=values[model.BRUTTO],
        net=values[model.NETTO],
        vat=values[model.MWST],
        status=values[model.STATUS],
        document_type=types.get(document["document_type"], ""),
        link=f"http://localhost:{settings['PORT_ARCHIV']}/documents/{document['id']}/details",
    )


def open_rows(paperless: Paperless) -> list[dict]:
    """The documents that wait for a person, as Paperless has them, oldest first. Without their text."""
    query = json.dumps([model.STATUS, "exact", paperless.options(model.STATUS)[model.PRUEFEN]])
    return list(
        paperless.all("documents/", custom_field_query=query, fields=f"{DOCUMENT_FIELDS},notes,tags", ordering="id")
    )


def signed(record: Record, field: str = "gross") -> Decimal | None:
    """The amount as it counts in its category. A Gutschrift always reduces, however its sign was stored."""
    amount = getattr(record, field)
    if amount is None:
        return None
    return -abs(amount) if record.document_type == model.GUTSCHRIFT else amount


def missing(record: Record) -> list[str]:
    """What a person still has to fill in, so that the document counts in the right place."""
    category = model.categories().get(record.category)
    unclear = category is None or category.name == model.UNKLAR
    gaps = ["Kategorie"] if unclear else []
    if (
        record.gross is None
        and record.document_type in model.INVOICE_TYPES
        and (unclear or record.direction != "neutral")
    ):
        gaps.append("Betrag")
    if category and category.rental and not record.property:
        gaps.append("Objekt")
    return gaps


def state_dir(settings: Settings) -> Path:
    """The worker's own folder: DATA_DIR inside the container, DATA_DIR/worker on the PC. Both are the same folder."""
    return settings.data_dir if in_container() else settings.data_dir / "worker"


def replace_file(path: Path, data: bytes) -> None:
    """Write next to the target and swap, so that nobody ever sees half a file."""
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temp.write_bytes(data)
        if temp.read_bytes() != data:
            raise OSError("Eine Datei wurde nicht vollständig geschrieben.")
        try:
            temp.replace(path)
        except OSError as e:
            if e.errno in IN_USE and path.exists():
                raise FileInUse from None
            raise
    finally:
        temp.unlink(missing_ok=True)
