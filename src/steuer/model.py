"""Names shared by every part: fields, tags, document types, states, categories and properties."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

from .settings import config_dir

KATEGORIE, OBJEKT, JAHR = "Steuerkategorie", "Objekt", "Steuerjahr"
BRUTTO, NETTO, MWST, NUMMER, STATUS = "Brutto", "Netto", "MwSt", "Rechnungsnummer", "Prüfstatus"
FIELDS = {
    KATEGORIE: "select",
    OBJEKT: "select",
    JAHR: "integer",
    BRUTTO: "monetary",
    NETTO: "monetary",
    MWST: "monetary",
    NUMMER: "string",
    STATUS: "select",
}

AUTO, HAND, ABGELEGT, PRUEFEN = "automatisch geprüft", "von Hand geprüft", "nur abgelegt", "prüfen"
STATES = (AUTO, HAND, ABGELEGT, PRUEFEN)
COUNTED = frozenset({AUTO, HAND})  # only these states are part of a sum

TAG_READ, TAG_EXCEL = "ki-lesen", "Excel"
RECHNUNG, GUTSCHRIFT = "Rechnung", "Gutschrift"
DOCUMENT_TYPES = (RECHNUNG, GUTSCHRIFT, "Bescheinigung", "Abrechnung", "Sonstiges")
INVOICE_TYPES = frozenset({RECHNUNG, GUTSCHRIFT})
UNKLAR = "Unklar"
MIN_REFERENCE = 5  # shorter numbers of a property would be found by chance in many documents
SPREADSHEETS = (".xlsx", ".xlsm", ".xls", ".ods", ".csv")


@dataclass(frozen=True)
class Category:
    name: str
    hint: str
    direction: str  # einnahme | ausgabe | neutral
    rental: bool


@dataclass(frozen=True)
class Property:
    name: str
    addresses: tuple[str, ...]
    place: str
    references: tuple[str, ...]


@dataclass(frozen=True)
class Properties:
    own_addresses: tuple[str, ...]
    items: tuple[Property, ...]


@cache
def categories(path: Path | None = None) -> dict[str, Category]:
    path = path or config_dir() / "kategorien.yaml"
    rows = yaml.safe_load(path.read_text("utf-8"))["kategorien"]
    result = {r["name"]: Category(r["name"], r["hinweis"], r["richtung"], bool(r.get("objekt"))) for r in rows}
    if UNKLAR not in result:
        raise ValueError(f'Die Kategorie "{UNKLAR}" muss in kategorien.yaml stehen.')
    return result


def properties(path: Path | None = None) -> Properties:
    """No file means no rented properties. Not cached: the worker must see changes."""
    path = path or config_dir() / "objekte.yaml"
    data = (yaml.safe_load(path.read_text("utf-8")) if path.exists() else None) or {}
    items = tuple(
        Property(
            o["name"],
            tuple(o.get("adressen") or [o["name"]]),
            o.get("ort") or "",
            tuple(str(k) for k in o.get("kennungen") or ()),
        )
        for o in data.get("objekte") or ()
    )
    return Properties(tuple(data.get("eigene_adressen") or ()), items)
