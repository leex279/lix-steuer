"""Which house the program suggests. A wrong suggestion is worse than none, so most rows here expect none."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from steuer import checks, model, suggest
from tests.test_fixtures import ENTRIES, FOLDER, PROPERTIES, needs_fonts, sheets  # noqa: F401

CATEGORIES = model.categories(Path(__file__).parents[1] / "config" / "kategorien.yaml")
HOUSES = model.Properties(
    ("Musterweg 1",), (model.Property("Birkenallee 7", ("Birkenallee 7",), "12345 Musterstadt", ("WG-4711-22",)),)
)
LETTER = """Muster Haustechnik · Werkstr. 5 · 12345 Musterstadt
Herrn Max Mustermann
Musterweg 1
12345 Musterstadt

Rechnung Nr. 2025-0815
"""


def letters():
    for file in sorted((FOLDER / "adressen").glob("*.yaml")):
        content = yaml.safe_load(file.read_text("utf-8"))
        for letter in content["belege"]:
            letter["rental"] = CATEGORIES[letter["kategorie"]].rental
            yield model.Properties((content["eigene_adresse"],), ()), letter


LETTERS = list(letters())


def found(body: str, properties: model.Properties = HOUSES, refused=()) -> str | None:
    suggestion = suggest.suggest(LETTER + body, properties, refused)
    return suggestion and suggestion.address


def finds_itself(suggestion: suggest.Suggestion, text: str, properties: model.Properties) -> bool:
    """What happens after the person confirmed: the same document has to find the new property."""
    new = model.Property("neu", (suggestion.address,), suggestion.place, ())
    return checks.find_properties(text, replace(properties, items=(*properties.items, new))) == ["neu"]


# whole documents --------------------------------------------------------------


def test_made_up_letters():
    """66 letters, partly written by somebody who did not know the rules. The five missing ones are known."""
    right, missing = [], []
    for properties, letter in LETTERS:
        suggestion = suggest.suggest(letter["text"], properties)
        if suggestion is None:
            missing += [letter["nr"]] if letter["adresse"] and letter["rental"] else []
            continue
        assert letter["rental"] and letter["adresse"], f"{letter['nr']}: {suggestion}"
        assert checks.same_address(suggestion.address, letter["adresse"]), f"{letter['nr']}: {suggestion}"
        assert finds_itself(suggestion, letter["text"], properties), letter["nr"]
        right.append(letter["nr"])
    assert (len(LETTERS), len(right)) == (66, 40)
    assert missing == ["b32", "c06", "c09", "c15", "c17"]


def test_place_of_made_up_letters():
    """Empty is fine, the person writes it. A wrong place would hide the document again."""
    for properties, letter in LETTERS:
        suggestion = suggest.suggest(letter["text"], properties)
        if suggestion and suggestion.place:
            assert letter["ort"], letter["nr"]
            assert suggestion.place in letter["ort"] or suggestion.place.split()[-1] == letter["ort"].split()[-1]


def test_numbers_of_made_up_letters():
    """Only one offered number is none of the house, from a notary. The person chooses anyway."""
    other = []
    for properties, letter in LETTERS:
        suggestion = suggest.suggest(letter["text"], properties)
        for _, number in suggestion.references if suggestion else ():
            if number not in letter["kennungen"]:
                other.append((letter["nr"], number))
    assert other == [("a13", "881 204 773")]


# Text recognition changes the other ones, only `steuer smoke` sees what is left of them.
READABLE = [e for e in ENTRIES if e["art"] in ("pdf", "eml")]


@needs_fonts
@pytest.mark.parametrize("entry", READABLE, ids=lambda e: e["datei"][:-4])
def test_document_whose_house_is_not_in_the_list(entry, sheets):  # noqa: F811
    # 22 names only the loan, 41 a house that really is not in the list.
    expected = {"22": None, "41": "Birkenallee 7"}.get(entry["datei"][:2], entry["objekt"])
    text = sheets[entry["datei"]]
    others = replace(PROPERTIES, items=tuple(p for p in PROPERTIES.items if p.name != entry["objekt"]))
    suggestion = suggest.suggest(text, others)
    if expected is None:
        assert suggestion is None
    else:
        assert suggestion and checks.same_address(suggestion.address, expected)
        assert finds_itself(suggestion, text, others)


@needs_fonts
def test_document_whose_house_is_in_the_list(sheets):  # noqa: F811
    known = [e["datei"] for e in READABLE if e["objekt"]]
    assert [name for name in known if suggest.suggest(sheets[name], PROPERTIES)] == []


@needs_fonts
def test_private_documents(sheets):  # noqa: F811
    """Together with the letters 24 documents that have nothing to do with a rented house. Here also the scans."""
    private = [e["datei"] for e in ENTRIES if e["datei"] in sheets and not CATEGORIES[e["kategorie"]].rental]
    assert len(private) + sum(not letter["rental"] for _, letter in LETTERS) == 24
    assert [name for name in private if suggest.suggest(sheets[name], PROPERTIES)] == []


# who is asked -----------------------------------------------------------------


def test_everything_the_person_sees():
    text = LETTER + "Einsatzort:   Lindenstr. 12a – 12345 Musterstadt\nKunden-Nr. 700123 Vertrag Nr. WV-2024/117"
    assert suggest.suggest(text, HOUSES) == suggest.Suggestion(
        address="Lindenstr. 12a",
        place="12345 Musterstadt",
        line="Einsatzort: Lindenstr. 12a - 12345 Musterstadt",
        references=(("Vertrag Nr.", "WV-2024/117"),),
    )


def test_without_own_address():
    """Then the own home could be suggested. The page asks for it first."""
    assert found("Objekt: Lindenstraße 12") == "Lindenstraße 12"
    assert found("Objekt: Lindenstraße 12", replace(HOUSES, own_addresses=())) is None


@pytest.mark.parametrize("own", ["Musterweg 1", "MUSTERWEG 1", "Mustervveg 1", "Muslerweg 1"])
def test_own_home(own):
    """Also with a letter or two misread, as from a scan."""
    assert found(f"Lieferadresse: {own}, 12345 Musterstadt") is None


@pytest.mark.parametrize(
    "known",
    [
        "Objekt: Birkenallee 7",
        "Objekt: BIRKEN-ALLEE 7",
        "Objekt: Birkenaliee 7",
        "Objekt: Birkena1lee 7",
        "Objekt: Birkenallee 7, 12354 Musterstadt",
        "Objekt: Lindenstraße 12, Vertrag WG-4711-22",
        "Objekt: Lindenstraße 12\nObjekt: Birkenallee 7",
    ],
)
def test_known_property(known):
    """Nothing to create, or the list needs a correction and not a second entry."""
    assert found(known) is None


@pytest.mark.parametrize("refused", ["Lindenstr. 12", "LINDEN-STRASSE 12", "Lindenstraße 12, 12345 Musterstadt"])
def test_refused_address(refused):
    assert found("Objekt: Lindenstraße 12", refused=[refused]) is None
    assert found("Objekt: Lindenstraße 12a", refused=[refused]) == "Lindenstraße 12a"
    assert found("Objekt: Lindenstraße 12\nObjekt: Rosenweg 3", refused=[refused]) == "Rosenweg 3"


@pytest.mark.parametrize(
    "two",
    [
        "Objekt: Lindenstraße 12 und Rosenweg 3",
        "Objekt: Lindenstraße 12\nObjekt: Rosenweg 3",
        "Mietwohnung Lindenstraße 12 und Lindenstraße 12a",
        "Objekt: Lindenstraße 12 und 14",
    ],
)
def test_two_houses(two):
    assert found(two) is None


# addresses --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "address"),
    [
        ("Objekt: Lindenstraße 12", "Lindenstraße 12"),
        ("Objekt: Lindenstr.12", "Lindenstr. 12"),
        ("Objekt: LINDENSTRASSE 12 A", "LINDENSTRASSE 12 A"),
        ("Objekt: Lindenstraße Nr. 12", "Lindenstraße 12"),
        ("Objekt: Lindenstraße 5-7", "Lindenstraße 5-7"),
        ("Objekt: Lindenstraße 102/104", "Lindenstraße 102/104"),
        ("Objekt: Lindenstraße 4½", "Lindenstraße 4 1/2"),
        ("Objekt: Lindenstraße 4 1/2 Zoll Kugelhahn", "Lindenstraße 4"),
        ("Objekt: Lindenstraße 12 / 3. OG", "Lindenstraße 12"),
        ("Objekt: Lindenstraße 12, 3 Zimmer", "Lindenstraße 12"),
        ("Objekt: Johann-Sebastian-Bach-Str. 8", "Johann-Sebastian-Bach-Str. 8"),
        ("Objekt: Heinrich Heine Straße 8", "Heinrich Heine Straße 8"),
        ("Objekt: St. Georg Straße 8", "St. Georg Straße 8"),
        ("Objekt Berliner Straße 8", "Berliner Straße 8"),
        ("Objekt: Alte Landstraße 8", "Alte Landstraße 8"),
        ("Objekt: Alter Markt 8", "Alter Markt 8"),
        ("Objekt: Straße des 17. Juni 8", "Straße des 17. Juni 8"),
        ("Objekt: An der alten Mühle 8", "An der alten Mühle 8"),
        ("Objekt: Steinacker 8", "Steinacker 8"),
        ("Mietwohnung in der Goethestraße 8", "Goethestraße 8"),
        ("Mietwohnung im Rosenweg 8", "Rosenweg 8"),
        ("Mietwohnung: Am Kirchweg 8", "Am Kirchweg 8"),
        ("Objekt: Breite\nStraße 8", "Breite Straße 8"),
        ("Objekt: Geschwister-Scholl-\nStraße 8", "Geschwister-Scholl-Straße 8"),
        ("Objekt: Linden-\nstraße 8", "Lindenstraße 8"),
    ],
)
def test_address(line, address):
    assert found(line) == address


@pytest.mark.parametrize(
    "line",
    [
        "Objekt: Wohnung 3",
        "Objekt: Stellplatz 12",
        "Mietobjekt Garage Platz 12",
        "In Ihrer Mietwohnung, Ansprechpartner Herr Platz 3",
        "Grundstück: Flur 7, Flurstück 112",
        "Lieferadresse: Packstation 145, 12345 Musterstadt",
        "Objekt: Max Mustermann 12",
        "Objekt: Bau 12",
        "Einnahmen Mietobjekt Januar 25",
        "Bauvorhaben in Musterstadt 12 Fenster getauscht",
        "Objekt: Lindenstraße, Nr. 12",  # `find_properties` does not know this spelling, so confirming would not help
        "Objekt: Lindenstraße 12 A. Muster",
        "Objekt: Lindenstraße 12 - 3 Zimmer",
        "Mietwohnung in der Lindenstraße 75 m²",
        "Mietwohnung in der Breiten Straße 8",  # it is called "Breite Straße"
        "In Ihrem Mietshaus haben wir im Garten 2 Bäume gefällt",
        "In Ihrer Mietwohnung haben wir am Fallrohr 2 Schellen ersetzt",
    ],
)
def test_no_address(line):
    assert found(line) is None


# what speaks for it, and what against it ----------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "Bauvorhaben Lindenstraße 12",
        "Verbrauchsstelle\nLindenstraße 12",
        "Lieferadresse\nBeispiel Bau GmbH\nLindenstraße 12",
        "Wohngebäudeversicherung für das Mehrfamilienhaus Lindenstraße 12",
        "Wir haben in Ihrer Mietwohnung in der\nLindenstraße 12 gearbeitet.",
        "WEG Lindenstraße 12",
        "Lindenstraße 12, 2. OG links",
        "Lindenstraße 12, 12345 Musterstadt, Wohnung 3",
        "Frau\nErika Beispiel\nLindenstraße 12\n12345 Musterstadt",  # the owner writes to the tenant
    ],
)
def test_speaks_for_it(line):
    assert found(line) == "Lindenstraße 12"


@pytest.mark.parametrize(
    "line",
    [
        "Lindenstraße 12",
        "Frau Beispiel ist jetzt wohnhaft Lindenstraße 12, 2. OG",
        "Frau Beispiel ist jetzt wohnhaft\nLindenstraße 12, 2. OG",
        "Lieferadresse: Filiale Lindenstraße 12",
        "Ihr Einfamilienhaus Lindenstraße 12",
        "Unsere Filiale Lindenstraße 12, Erdgeschoss",
        "Wir danken für den Auftrag in Ihrer Mietwohnung. Besuchen Sie uns: Lindenstraße 12",
        "Haus- und Grundstücksverwaltung Beispiel, Lindenstraße 12",
        "Ihr Ansprechpartner\nHerr Vorlage\nLindenstraße 12\n54321 Beispielhausen",
        "Frau Vorlage\nBeispiel Bau, Lindenstraße 12, 54321 Beispielhausen",
        "WEG- und Mietverwaltung, Lindenstraße 12, Tel. 01234 5678",
        "Immobilie Beispiel GmbH, Lindenstraße 12, 12345 Musterstadt",
    ],
)
def test_speaks_against_it(line):
    assert found(line) is None


@pytest.mark.parametrize(
    "lines", ["Lieferadresse\nRosenweg 3\nLindenstraße 12", "Objekt: Rosenweg 3, Dachgeschoss\nLindenstraße 12"]
)
def test_label_speaks_only_for_the_next_address(lines):
    assert found(lines) == "Rosenweg 3"


def test_letterhead_above_the_own_address():
    """Without a telephone number the sender looks like a house: "Mietverwaltung", then an address."""
    head = "Erika Beispiel\nMietverwaltung\nLindenstraße 12\n12345 Musterstadt\n"
    assert suggest.suggest(head + LETTER, HOUSES) is None
    assert found(head) == "Lindenstraße 12"


# place ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "place"),
    [
        ("Objekt: Lindenstraße 12, 54321 Beispielhausen", "54321 Beispielhausen"),
        ("Objekt: Lindenstraße 12, 2. OG, 54321 Bad Beispiel", "54321 Bad Beispiel"),
        ("Objekt: Lindenstraße 12\nD-54321 Neustadt an der Probe", "54321 Neustadt an der Probe"),
        ("Objekt: Lindenstraße 12 |\n| 54321 Beispielhausen", "54321 Beispielhausen"),
        ("Objekt: 54321 Beispielhausen, Lindenstraße 12", "54321 Beispielhausen"),
        ("Objekt: Lindenstraße 12, 54321 Beispielhausen am Mai 2025", "54321 Beispielhausen"),
        # Another address or another topic comes in between.
        ("Objekt: Lindenstraße 12, Eigentümer Musterweg 1, 54321 Beispielhausen", ""),
        ("Objekt: Lindenstraße 12, Heizung gewartet, Bericht an Erika Vorlage, 54321 Beispielhausen", ""),
        # With two columns, the position decides.
        ("Einsatzort\nMusterweg 1 Lindenstraße 12\n12345 Musterstadt 54321 Beispielhausen", "54321 Beispielhausen"),
        ("Einsatzort\nLindenstraße 12 Musterweg 1\n54321 Beispielhausen 12345 Musterstadt", "54321 Beispielhausen"),
        ("Einsatzort\nLindenstraße 12 Musterweg 1\n54321 Beispielhausen", ""),
        # Without post code only a town that the letter names elsewhere too.
        ("Objekt: Lindenstraße 12, Musterstadt", "Musterstadt"),
        ("Objekt: Musterstadt, Lindenstraße 12", "Musterstadt"),
        ("Objekt: Lindenstraße 12, Bad Probe\nAmtsgericht 54321 Bad Beispiel", ""),
        ("Objekt: Lindenstraße 12, Probe a. d. Muster\nAmtsgericht 54321 Probe an der Muster", "Probe a. d. Muster"),
        ("Objekt: Lindenstraße 12, Dachboden", ""),
        ("Objekt: Lindenstraße 12", ""),
    ],
)
def test_place(body, place):
    assert suggest.suggest(LETTER + body, HOUSES).place == place


# numbers ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "numbers"),
    [
        ("Darlehensnummer: 600 418 2277", ["600 418 2277"]),
        ("Versicherungsschein-Nr. GV 4711-22/33", ["GV 4711-22/33"]),
        ("Kassenzeichen 5.0120.004471.8", ["5.0120.004471.8"]),
        ("Vertragskonto 2000 551 874 Marktlokation 50 000 111 222", ["2000 551 874", "50 000 111 222"]),
        ("Das Vertragskonto 2000 551 874.", ["2000 551 874"]),
        ("Zähler-Nr. 8813-0472 366 m³", ["8813-0472"]),  # not the reading
        ("Zähler-Nr. 77 041 563 21.908 kWh", ["77 041 563"]),
        ("Kunden-Nr. 700123 Vertragsnummer 55-1234", ["55-1234"]),
        ("Kunden-Nr. 700123", []),
        ("Kunden- und Vertragsnummer 700123", []),
        ("Kunden-Nr./Vertragsnummer 700123", []),
        ("Debitor 70 0123\nVertrag 700123", []),
        ("Vertrag 4711", []),  # too short to find anything
        ("Vertrag 01.02.2025", []),
        ("Darlehen 150.000,00 EUR", []),
        ("Darlehen 150000 EUR", []),
        ("Objekt 54321 Beispielhausen", []),
    ],
)
def test_numbers(line, numbers):
    text = LETTER + "Objekt: Lindenstraße 12\n" + line
    references = suggest.suggest(text, HOUSES).references
    assert [number for _, number in references] == numbers
    for _, number in references:
        new = model.Property("neu", (), "", (number,))
        assert checks.find_properties(text, model.Properties((), (new,))) == ["neu"]


@pytest.mark.parametrize(
    "filler",
    [
        "Wartung am 12.03.2025 im Keller 3 mal, Teil 4711 Lindenstraße 12 " * 1500,
        "Objekt: Lindenstraße 12\n" * 4000,
        "".join(f"Objekt: Lindenstraße 12, Vertrag {7000000 + i}\n" for i in range(2500)),
        "\r\f" * 50_000,
    ],
    ids=["line", "addresses", "numbers", "spaces"],
)
def test_long_document(filler):
    """The person waits for it, and a stranger wrote the document."""
    start = time.perf_counter()
    suggest.suggest(LETTER + filler, HOUSES)
    assert time.perf_counter() - start < 5
