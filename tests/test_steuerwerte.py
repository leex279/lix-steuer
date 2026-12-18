"""config/steuerwerte.yaml: the format, and values that were compared with the law text on the date in the file."""

import re
from datetime import date
from pathlib import Path

import pytest
import yaml

DATA = yaml.safe_load((Path(__file__).resolve().parents[1] / "config" / "steuerwerte.yaml").read_text("utf-8"))
VALUES = DATA["werte"]
YEARS = (2024, 2025, 2026)


def value(topic: str, year: int) -> str:
    found = [w["wert"] for w in VALUES if topic in w["thema"] and year in w["gilt"]]
    assert len(found) == 1, f"{topic} {year}"
    return found[0]


def test_every_entry_is_complete():
    assert DATA["geprueft_am"] >= date(2026, 12, 18)
    for w in VALUES:
        assert set(w) - {"damals"} == {"thema", "gilt", "paragraf", "wert", "link"}, w["thema"]
        assert re.match(r"§ \w+", w["paragraf"]) and w["paragraf"].split()[-1] in ("EStG", "EStDV", "UStG", "AO")
        number = re.search(r"§ (\w+)", w["paragraf"])[1]
        assert re.fullmatch(rf"https://www\.gesetze-im-internet\.de/\w+/__{number}\.html", w["link"]), w["thema"]


def test_every_topic_has_exactly_one_value_per_year():
    for topic in {w["thema"] for w in VALUES}:
        years = sorted(y for w in VALUES if w["thema"] == topic for y in w["gilt"])
        assert years == list(YEARS), topic


@pytest.mark.parametrize(
    ("topic", "year", "expected"),
    [
        ("Geringwertige", 2025, "800 Euro"),
        ("Homeoffice", 2025, "1.260 Euro"),
        ("Kleinunternehmer", 2024, "22.000 Euro"),
        ("Kleinunternehmer", 2025, "25.000 Euro"),
        ("Aufbewahrung von Rechnungen", 2024, "10 Jahre"),
        ("Aufbewahrung von Rechnungen", 2025, "Rechnungen 8 Jahre"),
        ("15-Prozent", 2025, "drei Jahren"),
        ("Erhaltungskosten", 2026, "zwei bis fünf Jahre"),
        ("Handwerker", 2026, "1.200 Euro"),
        ("Entfernungspauschale", 2026, "ab dem ersten Kilometer"),
        ("Grundfreibetrag", 2026, "12.348 Euro"),
    ],
)
def test_checked_values(topic, year, expected):
    assert expected in value(topic, year)
