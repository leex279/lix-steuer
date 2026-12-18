"""The made-up documents, their manifest and the rules of the worker have to agree, or `steuer smoke` proves nothing."""

from __future__ import annotations

import email
import email.policy
import json
import re
from datetime import date
from decimal import Decimal

import pytest

from steuer import checks, model
from tests.fixtures import erzeugen

FOLDER = erzeugen.HERE
ENTRIES = json.loads((FOLDER / "erwartet.json").read_text("utf-8"))
PROPERTIES = model.properties(FOLDER / "objekte.yaml")
KEYS = {
    "datei", "art", "typ", "kategorie", "objekt", "absender", "datum", "jahr", "nummer", "brutto", "netto", "mwst",
    "status", "eingang", "zweck",
}  # fmt: skip
RECEIPTS = [e for e in ENTRIES if e["art"] != "xlsx"]
WRONG_SUM = "39-rechnung-bodenleger.pdf"
ISSUED_LATER = "22-zinsbescheinigung.pdf"  # from January 2025, about the interest of 2024

needs_fonts = pytest.mark.skipif(not erzeugen.WINDOWS_FONTS.exists(), reason="the documents use fonts of Windows")


def names(entries):
    return [e["datei"] for e in entries]


@pytest.fixture(scope="module")
def sheets():
    """What each document says, taken before it becomes a file. So the scans can be checked as well."""
    found = {}
    with pytest.MonkeyPatch.context() as patch:
        for beleg in erzeugen.BELEGE:
            drawn = []
            for output in ("to_pdf", "to_scan", "to_photo"):
                patch.setattr(erzeugen, output, lambda sheet, *_, drawn=drawn, **__: drawn.append(sheet) or b"")
            beleg.draw()
            if drawn:
                found[beleg.expected["datei"]] = as_text(drawn[0])
    return found


def as_text(sheet) -> str:
    """Every baseline as one line with single spaces, the way Paperless stores text with a clean layout.

    This cannot show what pdftotext or OCR may do to a table. Only `steuer smoke` sees the real text.
    """
    result = []
    for page in sheet.pages:
        lines = {}
        for kind, *args in page:
            if kind == "text":
                x, y, text, font, size, style, align, _ = args
                x -= sheet.width_of(text, size, style, font) * {"l": 0, "c": 0.5, "r": 1}[align]
                lines.setdefault(round(y * 2), []).append((x, text))
        for _, parts in sorted(lines.items()):
            result.append(" ".join(text for _, text in sorted(parts)))
    return "\n".join(result)


# manifest and files ----------------------------------------------------------


def test_manifest_and_folder_have_the_same_files():
    assert sorted(names(ENTRIES)) == sorted(f.name for f in (FOLDER / "belege").iterdir())
    assert sum(f.stat().st_size for f in (FOLDER / "belege").iterdir()) < 15_000_000


@needs_fonts
def test_generating_again_changes_nothing(tmp_path):
    """Also proves that the committed files are the ones the other tests look at."""
    erzeugen.main(tmp_path)
    assert (tmp_path / "erwartet.json").read_bytes() == (FOLDER / "erwartet.json").read_bytes()
    changed = [n for n in names(ENTRIES) if (tmp_path / "belege" / n).read_bytes() != content(n)]
    assert changed == [], "run tests/fixtures/erzeugen.py and commit the result"


def content(name: str) -> bytes:
    return (FOLDER / "belege" / name).read_bytes()


@pytest.mark.parametrize("entry", ENTRIES, ids=names(ENTRIES))
def test_entry_uses_only_names_the_program_knows(entry):
    assert entry.keys() == KEYS
    assert entry["eingang"] in ("drop", "mail", "import") and entry["zweck"]
    if entry["art"] == "xlsx":
        assert entry["status"] == [None]
        return
    category = model.categories()[entry["kategorie"]]
    assert entry["typ"] in model.DOCUMENT_TYPES and set(entry["status"]) <= set(model.STATES)
    assert entry["objekt"] in {None, *(p.name for p in PROPERTIES.items)}
    if not category.rental:
        assert entry["objekt"] is None
    if entry["datum"] and entry["datei"] != ISSUED_LATER:
        assert entry["jahr"] == int(entry["datum"][:4])


@pytest.mark.parametrize("entry", ENTRIES, ids=names(ENTRIES))
def test_kind_of_file(entry):
    """Scans and photos carry no text, so Paperless has to recognise it."""
    data = content(entry["datei"])
    if entry["art"] == "eml":
        mail = email.message_from_bytes(data, policy=email.policy.default)
        data = next(mail.iter_attachments()).get_content()
        assert entry["brutto"].replace(".", ",") not in mail.get_body().get_content()
    start = {"foto": b"\xff\xd8", "xlsx": b"PK"}.get(entry["art"], b"%PDF")
    assert data.startswith(start)
    if start == b"%PDF":
        # Embedded fonts mean text; a scan has only pictures.
        assert (b"/FontFile2" in data) == (entry["art"] != "scan")
        assert (b"/Subtype /Image" in data) == (entry["art"] == "scan")


# amounts ---------------------------------------------------------------------


def test_net_and_vat_make_gross_except_in_the_wrong_invoice():
    full = [e for e in ENTRIES if e["netto"] and e["mwst"]]
    wrong = [e for e in full if Decimal(e["netto"]) + Decimal(e["mwst"]) != Decimal(e["brutto"])]
    assert names(wrong) == [WRONG_SUM] and wrong[0]["status"] == [model.PRUEFEN]
    assert len(full) > 20


@needs_fonts
@pytest.mark.parametrize("entry", RECEIPTS, ids=names(RECEIPTS))
def test_expected_values_stand_in_the_document(entry, sheets):
    text = sheets[entry["datei"]]
    english = entry["datei"] == "35-invoice-example-cloud.pdf"
    for key in ("brutto", "netto", "mwst"):
        if entry[key]:
            shown = f"{Decimal(entry[key]):,.2f}" if english else erzeugen.de(entry[key])
            # Two VAT rates are printed one by one; nobody but the reader adds them up.
            if not (entry["datei"] == "15-rechnung-buerobedarf.pdf" and key == "mwst"):
                assert re.search(rf"(?<![\d.,]){re.escape(shown)}(?!\d)", text), f"{key} {shown}"
    if entry["nummer"]:
        assert entry["nummer"] in text
    assert all(word in checks.fold(text) for word in checks.fold(entry["absender"]).split())


@needs_fonts
@pytest.mark.parametrize("entry", RECEIPTS, ids=names(RECEIPTS))
def test_rules_give_an_accepted_state_when_everything_is_read_correctly(entry, sheets):
    amounts = {model.BRUTTO: "brutto", model.NETTO: "netto", model.MWST: "mwst"}
    values = dict.fromkeys(model.FIELDS) | {model.KATEGORIE: entry["kategorie"], model.NUMMER: entry["nummer"]}
    values |= {name: Decimal(entry[key]) if entry[key] else None for name, key in amounts.items()}
    document = {"content": sheets[entry["datei"]], "created": entry["datum"] or "2025-12-01"}
    verdict = checks.judge(document | {"document_type": entry["typ"]}, values, PROPERTIES, date(2025, 12, 31))

    assert verdict.property == entry["objekt"]
    if entry["datei"].startswith("38-"):
        return  # only the comparison with the first copy can tell that it is a duplicate
    assert verdict.status in entry["status"], verdict.reasons
