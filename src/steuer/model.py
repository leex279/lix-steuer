"""Names shared by every part: fields, tags, document types, states, categories and properties."""

from __future__ import annotations

from collections.abc import Mapping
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
    option: str = ""  # id of its choice in the archive, remembered since it got a new name


@dataclass(frozen=True)
class Properties:
    own_addresses: tuple[str, ...]
    items: tuple[Property, ...]
    rejected: tuple[str, ...] = ()  # addresses on documents that are none of the person's houses

    @property
    def remembered(self) -> dict[str, str]:
        """By name the id of the choice in the archive, empty if the list does not know it."""
        return {p.name: p.option for p in self.items}

    def settled(self, options: Mapping[str, str]) -> list[str]:
        """The names that mean the same house here and in the archive, whose ids by label are `options`.

        After a change the archive has the old names for a while. If two were swapped, each stands at the other house.
        """
        return [name for name, option in own_choices(self.remembered, options).items() if options.get(name) == option]


def own_choices(wanted: Mapping[str, str], options: Mapping[str, str]) -> dict[str, str]:
    """Which choice of the archive belongs to which name. Names the archive does not have yet are missing.

    `wanted` are the names with the id each remembers, `options` the ids in the archive by label. A remembered id comes
    first, because its label may be an old one, and no choice belongs to two names.
    """
    known, own = set(options.values()), {}
    for name, option in wanted.items():
        if option in known and option not in own.values():
            own[name] = option
    free = {label: option for label, option in options.items() if option not in own.values()}
    return {name: own.get(name) or free[name] for name in wanted if name in own or name in free}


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
    items = tuple(map(property_of, data.get("objekte") or ()))
    return Properties(tuple(data.get("eigene_adressen") or ()), items, tuple(data.get("nicht_meine") or ()))


def property_of(entry: dict) -> Property:
    """One entry of objekte.yaml."""
    return Property(
        entry["name"],
        tuple(entry.get("adressen") or [entry["name"]]),
        str(entry.get("ort") or ""),
        tuple(str(k) for k in entry.get("kennungen") or ()),
        str(entry.get("archiv") or ""),
    )
