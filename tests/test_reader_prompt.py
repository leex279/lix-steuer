import json
import math

import pytest

from steuer import model, provision, reader_prompt

HOUSES = model.Properties(
    ("Musterweg 1",),
    tuple(
        model.Property(f"Lindenstraße {n}", (f"Lindenstraße {n}",), "12345 Musterstadt", (f"DL-000{n}",))
        for n in range(1, 21)
    ),
)


def estimate(text: str) -> int:
    """How Paperless-AI 4.11.0 counts tokens (src/server/ai/tokens.ts), for the characters used here."""

    def cost(c: str) -> float:
        if c.isascii():
            return 1 / 3.4 if c.isalpha() else 1 if c.isdigit() else 0.05 if c == " " else 0.5 if c == "\n" else 0.6
        return 1 / 2.5 if c.isalpha() else 1

    return math.ceil(sum(map(cost, text)))


def test_twenty_properties_leave_room_for_the_document():
    prompt = reader_prompt.system_prompt(model.categories(), HOUSES)
    # Paperless-AI adds the output format with all field options, and keeps 1000 tokens for the answer.
    added = 500 + estimate(", ".join(model.categories()))
    assert 8192 - 1000 - estimate(prompt) - added > 4000


def test_every_category_and_property_is_explained():
    prompt = reader_prompt.system_prompt(model.categories(), HOUSES)
    for c in model.categories().values():
        assert f"- {c.name}: {c.hint}" in prompt
    for p in HOUSES.items:
        assert f"- {p.name}, {p.place}" in prompt
        assert p.references[0] not in prompt  # only the worker needs the numbers
    assert "Musterweg 1" in prompt
    for name in model.DOCUMENT_TYPES:
        assert f"- {name}: " in prompt


def test_rental_categories_are_separate():
    prompt = reader_prompt.system_prompt(model.categories(), HOUSES)
    rental, other = prompt.split("für alle anderen Belege:")
    for c in model.categories().values():
        assert f"- {c.name}: " in (rental if c.rental else other)


def test_an_empty_list_says_that_every_house_is_missing_in_it():
    """On the first day the repair of a rented house would be filed as one at home otherwise."""
    prompt = reader_prompt.system_prompt(model.categories(), model.Properties((), ()))
    assert "Vermietete Immobilien:\nDie Liste ist noch leer." in prompt
    assert "Eigenes Zuhause, nicht vermietet: nicht bekannt" in prompt
    assert "fehlt es nur noch in der Liste" in prompt
    private = {name: c for name, c in model.categories().items() if not c.rental}
    assert "Immobilien:" not in reader_prompt.system_prompt(private, model.Properties((), ()))


def test_the_rule_for_amounts_is_there():
    prompt = reader_prompt.system_prompt(model.categories(), HOUSES)
    assert "Stehen Netto, MwSt und Gesamtbetrag im Text, immer alle drei Felder ausfüllen." in prompt
    for trap in ("Rate", "Skonto", "Restbetrag", "Lohnkosten", "Abschlagsrechnung", "Versicherungsteuer"):
        assert trap in prompt


def test_reader_fills_only_its_own_fields():
    fields = {f["value"]: f for f in json.loads(reader_prompt.custom_fields())["custom_fields"]}
    assert set(fields) == {"Steuerkategorie", "Brutto", "Netto", "MwSt", "Rechnungsnummer"}
    assert {name: f["data_type"] for name, f in fields.items()} == {name: model.FIELDS[name] for name in fields}
    assert fields["Brutto"]["currency"] == "EUR"


def test_backslash_cannot_break_the_settings_file():
    """Compose would end the value at \\' and refuse to start anything."""
    name = model.Property("Hof\\'s Ende\\", ("Hof 1",), "", ())
    text = reader_prompt.env_file(model.categories(), model.Properties((), (name,)))
    assert "- Hof/\\'s Ende/, Hof 1" in text


@pytest.mark.parametrize(
    ("wanted", "used", "expected"),
    [
        ({"A": "", "B": ""}, [], [("A", 1), ("B", 2)]),
        ({"B": "", "A": ""}, [], [("B", 2), ("A", 1)]),  # order of the file
        ({"A": "", "Neu": ""}, [], [("A", 1), ("Neu", None)]),  # B is unused and goes
        ({"A": "", "Neu": ""}, [2], [("A", 1), ("Neu", None), ("B", 2)]),  # B is used and stays
        ({"Neu": 1, "B": ""}, [1, 2], [("Neu", 1), ("B", 2)]),  # a new name for A, and A is not there twice
        ({"B": 1, "A": 2}, [1, 2], [("B", 1), ("A", 2)]),  # swapped
        ({"C": 1, "A": ""}, [1], [("C", 1), ("A", None)]),  # the new A does not get the documents of the old one
        ({"A": 2}, [1, 2], [("A", 2), ("A (früher)", 1)]),  # two with one label could not be told apart
        ({"A": 9, "B": 1}, [], [("A", None), ("B", 1)]),  # an id the archive has forgotten; 1 belongs to B
        ({"A": 9, "B": 9}, [], [("A", 1), ("B", 2)]),
        ({"X": 1, "Y": 1}, [], [("X", 1), ("Y", None)]),  # copied by hand in the file
    ],
)
def test_options_keep_their_ids(wanted, used, expected):
    current = [{"label": "A", "id": 1}, {"label": "B", "id": 2}]
    merged = provision.merge_options(current, wanted, lambda option: option in used)
    assert [(o["label"], o.get("id")) for o in merged] == expected
