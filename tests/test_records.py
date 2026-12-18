"""Amounts and years as the reports read them from the archive."""

from decimal import Decimal

import pytest
from test_report import FakePaperless

from steuer import model, records, settings
from steuer.paperless import money

SETTINGS = settings.Settings({"PORT_ARCHIV": "1"})


@pytest.mark.parametrize(
    ("stored", "expected"),
    [("EUR1415.86", "1415.86"), ("EUR-3.5", "-3.50"), ("12.00", "12.00"), ("USD49.00", None), ("", None), (None, None)],
)
def test_only_euros_are_an_amount(stored, expected):
    assert money(stored) == (Decimal(expected) if expected else None)


def test_one_foreign_amount_does_not_stop_the_reports():
    archive = FakePaperless()
    archive.add("2025-03-01", "Muster Inc.", "Software", Brutto="49.00", Prüfstatus=model.PRUEFEN)
    archive.documents[0]["custom_fields"][0]["value"] = "USD49.00"
    archive.add("2025-03-01", "Muster GmbH", "Dach", Brutto="1190.00", Prüfstatus=model.AUTO)
    assert [r.gross for r in records.read(archive, SETTINGS)] == [None, Decimal("1190.00")]


def test_a_document_without_a_date_counts_in_the_year_it_arrived():
    archive = FakePaperless()
    archive.add("1601-01-01", "Muster GmbH", "Altes Schreiben", Prüfstatus=model.ABGELEGT)
    archive.add("1601-01-01", "Muster GmbH", "Altes Schreiben", Prüfstatus=model.HAND, Steuerjahr=2023)
    assert [r.year for r in records.read(archive, SETTINGS)] == [2025, 2023]


def test_a_large_archive_is_read_completely_in_a_few_large_pages():
    archive = FakePaperless()
    for _ in range(2100):
        archive.add("2025-03-01", "Muster GmbH", "Rechnung", Brutto="1.00", Prüfstatus=model.AUTO)
    pages, get = [], archive.get
    archive.get = lambda path, **params: pages.append(path) or get(path, **params)
    assert [r.id for r in records.read(archive, SETTINGS)] == [d["id"] for d in archive.documents]
    assert pages.count("documents/") == 3
