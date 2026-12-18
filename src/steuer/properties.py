"""Dialog for the rented properties. They live in config/objekte.yaml, which is personal and not in Git."""

from __future__ import annotations

from pathlib import Path

import yaml

from . import model, wizard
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
    known = {o["name"].casefold() for o in data["objekte"]}
    while (
        not (name := input("\nName der Immobilie, zum Beispiel Lindenstraße 12: ").strip()) or name.casefold() in known
    ):
        print("Diesen Namen gibt es schon." if name else "Bitte einen Namen eingeben.")
    entry = {"name": name, "adressen": _addresses(name)}
    if place := input("Postleitzahl und Ort: ").strip():
        entry["ort"] = place
    if references := _references():
        entry["kennungen"] = references
    data["objekte"].append(entry)
    write(path, data)
    print(f"„{name}“ ist gespeichert.")


def _addresses(name: str) -> list[str]:
    print("Straße und Hausnummer, so wie sie auf Rechnungen stehen. Mehrere Eingänge bitte mit ; trennen.")
    while True:
        found = _several(f"Adresse [{name}]: ") or [name]
        if all(any(c.isdigit() for c in address) for address in found):
            return found
        if wizard.yes("Ohne Hausnummer kann es Verwechslungen geben. Trotzdem so übernehmen?", default=False):
            return found


def _references() -> list[str]:
    print(
        "Auf manchen Schreiben steht keine Adresse, nur eine Nummer. Mit diesen Nummern findet das Programm\n"
        "trotzdem die richtige Immobilie: Darlehensnummer der Bank, Kassenzeichen der Grundsteuer, Kundennummer\n"
        "bei Strom, Gas oder Wasser, Nummer der Gebäudeversicherung.\n"
        "Sie können das auch leer lassen und später ergänzen."
    )
    while True:
        found = _several("Nummern (mehrere mit ; trennen): ")
        if all(len(number) >= model.MIN_REFERENCE for number in found):
            return found
        least = model.MIN_REFERENCE
        print(f"Eine Nummer braucht mindestens {least} Zeichen, sonst steht sie zufällig auf anderen Belegen.")


def _several(question: str) -> list[str]:
    return [part.strip() for part in input(question).split(";") if part.strip()]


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
