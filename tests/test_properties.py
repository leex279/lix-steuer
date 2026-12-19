import itertools
import json

import pytest
import yaml

from steuer import cli, model, properties, provision, settings


@pytest.fixture
def answer(monkeypatch):
    def prepare(*answers: str) -> None:
        left = iter(answers)
        monkeypatch.setattr("builtins.input", lambda _="": next(left))

    return prepare


def test_first_setup(answer, tmp_path):
    path = tmp_path / "objekte.yaml"
    answer(
        "Musterweg 1",
        "Lindenstraße 12", "", "12345 Musterstadt", "DL-000111; 0012345",
        "j",
        "Altbau", "Am Markt 3; Am Markt 3a", "", "",
        "n",
    )  # fmt: skip
    properties.ask_all(None, path)
    assert model.properties(path) == model.Properties(
        ("Musterweg 1",),
        (
            # Leading zeros of a number survive.
            model.Property("Lindenstraße 12", ("Lindenstraße 12",), "12345 Musterstadt", ("DL-000111", "0012345")),
            model.Property("Altbau", ("Am Markt 3", "Am Markt 3a"), "", ()),
        ),
    )


def test_add_keeps_what_is_there(answer, tmp_path):
    path = tmp_path / "objekte.yaml"
    old = {
        "eigene_adressen": ["Musterweg 1"],
        "objekte": [{"name": "Lindenstraße 12", "adressen": ["Lindenstraße 12"], "notiz": "bleibt"}],
        "eigenes_feld": 1,
    }
    path.write_text(yaml.safe_dump(old, allow_unicode=True), "utf-8")
    # The same name in other letters is refused.
    answer("lindenstraße 12", "Bergstraße 7", "", "", "")
    properties.add(path)
    new = yaml.safe_load(path.read_text("utf-8"))
    assert new["objekte"].pop() == {"name": "Bergstraße 7", "adressen": ["Bergstraße 7"]}
    assert new == old


def test_questions_that_would_cause_mix_ups_are_asked_again(answer, tmp_path, capsys):
    path = tmp_path / "objekte.yaml"
    # An address without number and a three-digit customer number are found in other documents by chance.
    answer("Ferienwohnung", "", "n", "Seestraße 4", "", "123", "12345")
    properties.add(path)
    (item,) = model.properties(path).items
    assert (item.addresses, item.references) == (("Seestraße 4",), ("12345",))
    assert "zufällig" in capsys.readouterr().out


def test_own_home_is_no_property(answer, tmp_path, capsys):
    path = tmp_path / "objekte.yaml"
    properties.write(path, {"eigene_adressen": ["Musterweg 1"], "objekte": []})
    answer("Einliegerwohnung", "Muster-Weg 1", "Musterweg 1a", "", "")
    properties.add(path)
    (item,) = model.properties(path).items
    assert item.addresses == ("Musterweg 1a",)
    assert "eigene Adresse" in capsys.readouterr().out
    data = properties.read(path)
    assert properties.problems({"eigene_adressen": ["musterweg 1 A"]}, data).keys() == {"eigene_adressen"}
    assert properties.problems({"eigene_adressen": ["Musterweg 2"]}, data) == {}


def test_broken_file_is_not_overwritten(answer, tmp_path):
    path = tmp_path / "objekte.yaml"
    path.write_text("objekte:\n  - name: [offen\n", "utf-8")
    answer("Bergstraße 7", "", "", "")
    with pytest.raises(RuntimeError, match="Schreibfehler in Zeile"):
        properties.add(path)
    assert path.read_text("utf-8") == "objekte:\n  - name: [offen\n"


# changes ---------------------------------------------------------------------

LINDE, MARKT = "Lindenstraße 12", "Am Markt 3"


def entry(name, *addresses, place="", numbers=()) -> dict:
    return {"name": name, "adressen": [*(addresses or [name])], "ort": place, "kennungen": [*numbers]}


@pytest.fixture
def path(tmp_path):
    """Written by hand: no addresses, a number without quotes, and words this program does not know."""
    path = tmp_path / "objekte.yaml"
    path.write_text(
        "eigene_adressen: [Musterweg 1]\n"
        f"objekte:\n  - {{name: {LINDE}, notiz: bleibt, kennungen: [4711123]}}\n  - {{name: {MARKT}, ort: 12345}}\n"
        "eigenes_feld: 1\n",
        "utf-8",
    )
    return path


def test_change_replaces_what_the_person_sees_and_nothing_else(path):
    seen = properties.shown(properties.read(path)["objekte"][0])
    assert seen == entry(LINDE, numbers=["4711123"])
    properties.change(seen, entry("Haus am Park", LINDE, place="12345 Musterstadt"), "id-linde", path)
    data = yaml.safe_load(path.read_text("utf-8"))
    assert data == {
        "eigene_adressen": ["Musterweg 1"],
        "objekte": [
            # The address is written out, because the name no longer says it.
            {"name": "Haus am Park", "notiz": "bleibt", "adressen": [LINDE], "ort": "12345 Musterstadt",
             "archiv": "id-linde"},
            {"name": MARKT, "ort": 12345},
        ],
        "eigenes_feld": 1,
    }  # fmt: skip
    (linde, _) = model.properties(path).items
    assert linde == model.Property("Haus am Park", (LINDE,), "12345 Musterstadt", (), "id-linde")
    # Without a new name the id stays.
    properties.change(entry("Haus am Park", LINDE, place="12345 Musterstadt"), entry("Haus am Park"), path=path)
    assert yaml.safe_load(path.read_text("utf-8"))["objekte"][0] == {
        "name": "Haus am Park", "notiz": "bleibt", "adressen": ["Haus am Park"], "archiv": "id-linde"
    }  # fmt: skip


def test_remove_own_address_and_refused_address(path):
    properties.remove(entry(MARKT, place="12345"), path)
    properties.set_own(["Musterweg 1"], ["Musterweg 2", "Musterweg 3"], path)
    for address in ("Rosenweg 3", "Gartenweg 7", "Rosenweg 3"):
        properties.reject(address, path)
    assert yaml.safe_load(path.read_text("utf-8")) == {
        "eigene_adressen": ["Musterweg 2", "Musterweg 3"],
        "objekte": [{"name": LINDE, "notiz": "bleibt", "kennungen": [4711123]}],
        "eigenes_feld": 1,
        "nicht_meine": ["Rosenweg 3", "Gartenweg 7"],
    }
    assert model.properties(path).rejected == ("Rosenweg 3", "Gartenweg 7")


def test_what_was_changed_meanwhile_stays(path):
    before = path.read_bytes()
    old = entry(LINDE)  # somebody has added the number since
    for attempt in (
        lambda: properties.change(old, entry("Haus am Park"), "id-linde", path),
        lambda: properties.remove(old, path),
        lambda: properties.remove(entry("Gibt es nicht"), path),
        lambda: properties.set_own([], ["Musterweg 2"], path),
    ):
        with pytest.raises(properties.Conflict):
            attempt()
    assert path.read_bytes() == before


def test_a_name_must_be_free(path):
    data = properties.read(path)
    assert properties.problems({"name": MARKT.upper()}, data).keys() == {"name"}
    assert properties.problems({"name": MARKT.upper()}, data, old=LINDE).keys() == {"name"}
    assert properties.problems({"name": LINDE.upper()}, data, old=LINDE) == {}


# the same house under another name -------------------------------------------


class Archive:
    """The field "Objekt" as Paperless keeps it: documents have ids, and lose the value if their option is left out."""

    def __init__(self, *labels: str):
        self.options = [{"id": f"id-{n}", "label": label} for n, label in enumerate(labels)]
        self.numbers = itertools.count(len(labels))
        self.documents = {f"Beleg {label}": option["id"] for label, option in zip(labels, self.options, strict=True)}
        self.writes = 0

    def by_name(self, path):
        assert path == "custom_fields/"
        return {model.OBJEKT: {"id": 7, "data_type": "select", "extra_data": {"select_options": self.options}}}

    def get(self, path, custom_field_query=None, **_):
        if path == "trash/":
            return {"count": 0}
        return {"count": list(self.documents.values()).count(json.loads(custom_field_query)[2])}

    def patch(self, path, data):
        assert path == "custom_fields/7/"
        self.writes += 1
        self.options = [{"id": f"id-{next(self.numbers)}"} | o for o in data["extra_data"]["select_options"]]
        ids = {o["id"] for o in self.options}
        self.documents = {name: id if id in ids else None for name, id in self.documents.items()}

    def houses(self) -> dict[str, str | None]:
        labels = {o["id"]: o["label"] for o in self.options}
        assert len(set(labels.values())) == len(labels), "two houses with one name"
        return {name.removeprefix("Beleg "): labels.get(id) for name, id in self.documents.items()}


class Houses:
    """The list and the archive, changed like on the start page."""

    def __init__(self, path, *names):
        self.path, self.archive = path, Archive(*names)
        properties.write(path, {"objekte": [{"name": name} for name in names]})

    def rename(self, old: str, new: str) -> None:
        options = {o["label"]: o["id"] for o in self.archive.options}
        option = model.own_choices(model.properties(self.path).remembered, options).get(old)
        properties.change(self.seen(old), self.seen(old) | {"name": new}, option, self.path)

    def seen(self, name: str) -> dict:
        return next(properties.shown(o) for o in properties.read(self.path)["objekte"] if o["name"] == name)

    def apply(self) -> None:
        provision.sync_properties(self.archive, model.properties(self.path))


@pytest.mark.parametrize("at_once", [True, False], ids=["applied-at-the-end", "applied-after-each"])
@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ([(LINDE, "Haus am Park")], {LINDE: "Haus am Park", MARKT: MARKT}),
        ([(LINDE, "Altbau"), ("Altbau", "Haus am Park")], {LINDE: "Haus am Park", MARKT: MARKT}),
        ([(LINDE, "Altbau"), ("Altbau", LINDE)], {LINDE: LINDE, MARKT: MARKT}),
        ([(LINDE, "x"), (MARKT, LINDE), ("x", MARKT)], {LINDE: MARKT, MARKT: LINDE}),  # swapped
    ],
)
def test_documents_keep_their_house_under_a_new_name(tmp_path, names, expected, at_once):
    houses = Houses(tmp_path / "objekte.yaml", LINDE, MARKT)
    for old, new in names:
        houses.rename(old, new)
        if not at_once:
            houses.apply()
    # Stopped here, the archive still has the old names, and the next attempt ends the same way.
    houses.apply()
    assert houses.archive.houses() == expected
    writes = houses.archive.writes
    houses.apply()
    assert houses.archive.writes == writes, "nothing is left to do"
    assert {p.name for p in model.properties(houses.path).items} == set(expected.values())
    assert [p.addresses for p in model.properties(houses.path).items] == [(LINDE,), (MARKT,)]


def test_new_property_under_a_name_that_was_given_up_is_another_house(tmp_path):
    houses = Houses(tmp_path / "objekte.yaml", LINDE)
    houses.rename(LINDE, "Altbau")
    properties.save(entry(LINDE), houses.path)
    # Before the archive has it, the name leads to the old house there.
    own, options = model.properties(houses.path), {o["label"]: o["id"] for o in houses.archive.options}
    assert own.settled(options) == []
    houses.apply()
    assert houses.archive.houses() == {LINDE: "Altbau"}
    assert own.settled({o["label"]: o["id"] for o in houses.archive.options}) == ["Altbau", LINDE]


def test_deleted_property_keeps_its_documents_and_gets_them_back(tmp_path):
    houses = Houses(tmp_path / "objekte.yaml", LINDE, MARKT, "Leer 1")
    del houses.archive.documents["Beleg Leer 1"]
    for name in (LINDE, "Leer 1"):
        properties.remove(houses.seen(name), houses.path)
    houses.apply()
    assert houses.archive.houses() == {LINDE: LINDE, MARKT: MARKT}
    assert [o["label"] for o in houses.archive.options] == [MARKT, LINDE], "without documents nothing is left"
    properties.save(entry(LINDE), houses.path)
    houses.apply()
    assert houses.archive.houses() == {LINDE: LINDE, MARKT: MARKT} and len(houses.archive.options) == 2
    assert model.properties(houses.path).settled({o["label"]: o["id"] for o in houses.archive.options}) == [
        MARKT,
        LINDE,
    ]


def test_command_tells_the_archive_without_naming_anything(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    settings.save({"CONFIG_DIR": str(tmp_path)})
    houses = Houses(tmp_path / "objekte.yaml", LINDE)
    houses.rename(LINDE, "Haus am Park")
    monkeypatch.setattr(provision, "admin", lambda s: houses.archive)
    assert cli.main(["objekt", "abgleichen"]) == 1 and houses.archive.writes == 0
    assert "noch nicht fertig" in capsys.readouterr().err
    settings.save({"WORKER_TOKEN": "t"})
    assert cli.main(["objekt", "abgleichen"]) == 0
    assert houses.archive.houses() == {LINDE: "Haus am Park"}
    out, err = capsys.readouterr()
    assert out.count("\n") == 1 and not err and "Park" not in out and "Linde" not in out
