import pytest
import yaml

from steuer import model, properties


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


def test_broken_file_is_not_overwritten(answer, tmp_path):
    path = tmp_path / "objekte.yaml"
    path.write_text("objekte:\n  - name: [offen\n", "utf-8")
    answer("Bergstraße 7", "", "", "")
    with pytest.raises(RuntimeError, match="Schreibfehler in Zeile"):
        properties.add(path)
    assert path.read_text("utf-8") == "objekte:\n  - name: [offen\n"
