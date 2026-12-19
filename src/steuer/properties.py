"""The rented properties and the own address: dialog, rules and changes.

They live in config/objekte.yaml, which is personal and not in Git.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import yaml

from . import checks, model, provision, wizard
from . import settings as config

HEADER = """\
# Vermietete Immobilien und eigene Adresse. Diese Datei ist persönlich und wird nie ins Git übernommen.
# Ergänzen am einfachsten mit:  uv run steuer objekt add
# Eigene Kommentare in dieser Datei gehen dabei verloren.
"""


def ask_all(settings: config.Settings, path: Path | None = None) -> None:
    """Own address first, then one property after the other. Entries that exist already stay."""
    path = path or file()
    data = read(path)
    if not data["eigene_adressen"]:
        print(
            "\nIhre eigene Adresse\n"
            "Rechnungen für Ihre Häuser gehen meist an Ihr Zuhause. Damit das Programm beides nicht verwechselt,\n"
            "muss es wissen, wo Sie selbst wohnen. Die Angaben bleiben auf diesem PC."
        )
        data["eigene_adressen"] = _several("Straße und Hausnummer, zum Beispiel Musterweg 1 (mehrere mit ; trennen): ")
        write(path, data)
    print("\nIhre vermieteten Immobilien, bitte eine nach der anderen.")
    while True:
        add(path)
        if not wizard.yes("\nNoch eine vermietete Immobilie?"):
            return


def add(path: Path | None = None) -> None:
    path = path or file()
    data = read(path)
    while True:
        name = input("\nName der Immobilie, zum Beispiel Lindenstraße 12: ").strip()
        if not (problem := problems({"name": name}, data).get("name")):
            break
        print(problem)
    entry = {"name": name, "adressen": _addresses(name, data)}
    if place := input("Postleitzahl und Ort: ").strip():
        entry["ort"] = place
    if references := _references(data):
        entry["kennungen"] = references
    save(entry, path)
    print(f"„{name}“ ist gespeichert.")


def _addresses(name: str, data: dict) -> list[str]:
    print("Straße und Hausnummer, so wie sie auf Rechnungen stehen. Mehrere Eingänge bitte mit ; trennen.")
    while True:
        found = _several(f"Adresse [{name}]: ") or [name]
        if problem := problems({"adressen": found}, data).get("adressen"):
            print(problem)
            continue
        if not without_number(found):
            return found
        if wizard.yes(f"{WITHOUT_NUMBER} Trotzdem so übernehmen?", default=False):
            return found


def _references(data: dict) -> list[str]:
    print(
        "Auf manchen Schreiben steht keine Adresse, nur eine Nummer. Mit diesen Nummern findet das Programm\n"
        "trotzdem die richtige Immobilie: Darlehensnummer der Bank, Kassenzeichen der Grundsteuer, Kundennummer\n"
        "bei Strom, Gas oder Wasser, Nummer der Gebäudeversicherung.\n"
        "Sie können das auch leer lassen und später ergänzen."
    )
    while True:
        found = _several("Nummern (mehrere mit ; trennen): ")
        if not (problem := problems({"kennungen": found}, data).get("kennungen")):
            return found
        print(problem)


def _several(question: str) -> list[str]:
    return [part.strip() for part in input(question).split(";") if part.strip()]


# rules, the same for the dialog and the start page ----------------------------

WITHOUT_NUMBER = "Ohne Hausnummer kann es Verwechslungen geben."


def problems(entry: dict, data: dict, old: str | None = None) -> dict[str, str]:
    """What is wrong with the given parts of the file, by their name there.

    `data` is the file as it is, and `old` the present name of a property that is being changed.
    """
    found = {}
    if name := entry.get("name"):
        if name.casefold() in {o["name"].casefold() for o in data["objekte"] if o["name"] != old}:
            found["name"] = "Diesen Namen gibt es schon."
    elif "name" in entry:
        found["name"] = "Bitte einen Namen eingeben."
    if any(_at_home(address, data["eigene_adressen"]) for address in entry.get("adressen", ())):
        found["adressen"] = (
            "Das ist Ihre eigene Adresse, und die steht auf fast jedem Beleg. Vermieten Sie im eigenen Haus, dann "
            "schreiben Sie hier bitte zum Beispiel „Einliegerwohnung“ und tragen Sie die Nummern ein."
        )
    rented = [address for o in data["objekte"] for address in shown(o)["adressen"]]
    if any(_at_home(address, entry.get("eigene_adressen", ())) for address in rented):
        found["eigene_adressen"] = "Diese Adresse steht schon bei einer Immobilie. Bitte zuerst dort ändern."
    if any(len(number) < model.MIN_REFERENCE for number in entry.get("kennungen", ())):
        least = model.MIN_REFERENCE
        found["kennungen"] = (
            f"Eine Nummer braucht mindestens {least} Zeichen, sonst steht sie zufällig auf anderen Belegen."
        )
    return found


def _at_home(address: str, own: Iterable[str]) -> bool:
    """Whether the worker would find no house at this address, because it is the own one. Spelling does not matter."""
    house = (model.Property(address, (address,), "", ()),)
    here, elsewhere = (model.Properties(tuple(homes), house) for homes in (own, ()))
    return not checks.find_properties(address, here) and bool(checks.find_properties(address, elsewhere))


def without_number(addresses: list[str]) -> bool:
    """Such an address is found on documents of other houses too. The person may still want it."""
    return not all(any(c.isdigit() for c in address) for address in addresses)


# changes ---------------------------------------------------------------------


class Conflict(Exception):
    """The list is no longer as the person saw it, so nothing was written."""


def shown(entry: dict) -> dict:
    """An entry as a person sees it, with everything written out. Without an address, its name is the address."""
    p = model.property_of(entry)
    return {"name": p.name, "adressen": [*p.addresses], "ort": p.place, "kennungen": [*p.references]}


def find(seen: dict, data: dict) -> dict:
    """The entry that a person saw like this. Raises `Conflict` if it was changed or deleted meanwhile."""
    for entry in data["objekte"]:
        if shown(entry) == seen:
            return entry
    raise Conflict


def save(entry: dict, path: Path | None = None) -> None:
    """Add a property."""
    path = path or file()
    data = read(path)
    data["objekte"].append(_replaced({}, entry))
    write(path, data)


def change(seen: dict, entry: dict, option: str | None = None, path: Path | None = None) -> None:
    """Replace everything a person sees of a property. Raises `Conflict`.

    `option` is the id of its choice in the archive. It belongs to a new name: only by this id do the archive and its
    documents find the property again.
    """
    path = path or file()
    data = read(path)
    known = find(seen, data)
    _replaced(known, entry)
    if option:
        known["archiv"] = option
    write(path, data)


def _replaced(known: dict, entry: dict) -> dict:
    """Addresses are always written out: if the name stood for them, a new name would change what is found."""
    for key, value in shown(entry).items():
        if value:
            known[key] = value
        else:
            known.pop(key, None)
    return known


def remove(seen: dict, path: Path | None = None) -> None:
    """Take a property off the list. Its documents keep it and still count, see `provision.merge_options`."""
    path = path or file()
    data = read(path)
    data["objekte"].remove(find(seen, data))
    write(path, data)


def set_own(seen: list[str], addresses: list[str], path: Path | None = None) -> None:
    """Replace the own addresses. Raises `Conflict`."""
    path = path or file()
    data = read(path)
    if data["eigene_adressen"] != seen:
        raise Conflict
    data["eigene_adressen"] = addresses
    write(path, data)


def reject(address: str, path: Path | None = None) -> None:
    """Remember that an address on documents is none of the person's houses, so that it is not suggested again."""
    path = path or file()
    data = read(path)
    refused = data.get("nicht_meine") or []
    if address not in refused:
        write(path, {**data, "nicht_meine": [*refused, address]})


# file ------------------------------------------------------------------------


def file() -> Path:
    return config.config_dir() / "objekte.yaml"


def read(path: Path) -> dict:
    try:
        data = (yaml.safe_load(path.read_text("utf-8")) if path.exists() else None) or {}
    except yaml.YAMLError as e:
        line = f" in Zeile {e.problem_mark.line + 1}" if getattr(e, "problem_mark", None) else ""
        raise RuntimeError(f"config/{path.name} hat einen Schreibfehler{line}. Bitte dort korrigieren.") from None
    return {**data, "eigene_adressen": data.get("eigene_adressen") or [], "objekte": data.get("objekte") or []}


def write(path: Path, data: dict) -> None:
    """Replace the file in one step, so an interruption never leaves half a list."""
    text = HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, "utf-8", newline="\n")
    temp.replace(path)


# commands --------------------------------------------------------------------


def register(commands) -> None:
    sub = commands.add_parser("objekt", help="Vermietete Immobilien").add_subparsers(
        dest="objekt_command", required=True, metavar="BEFEHL"
    )
    sub.add_parser("add", help="Eine Immobilie ergänzen").set_defaults(run=_add)
    sub.add_parser("list", help="Alle Immobilien zeigen").set_defaults(run=_list)
    sub.add_parser("abgleichen", help="Die Namen ins Archiv übernehmen").set_defaults(run=_sync)


def _add(args) -> None:
    wizard.need_window()
    add()
    print('Damit neue Belege dieser Immobilie zugeordnet werden, bitte "start.cmd" noch einmal ausführen.')


def _list(args) -> None:
    properties = model.properties()
    for p in properties.items:
        print(f"{p.name}: {', '.join([*p.addresses, *([p.place] if p.place else [])])} ({len(p.references)} Nummern)")
    if not properties.items:
        print("Noch keine Immobilie eingetragen. Ergänzen mit:  uv run steuer objekt add")


def _sync(args) -> None:
    settings = config.load()
    if not settings.get("WORKER_TOKEN"):
        raise RuntimeError("Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.")
    # The account of the person, because no other may change a field.
    provision.sync_properties(provision.admin(settings), model.properties())
    print("Das Archiv kennt jetzt alle Immobilien aus Ihrer Liste.")
