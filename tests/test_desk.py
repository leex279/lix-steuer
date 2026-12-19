"""The numbers and decisions of the start page, with the made-up documents of test_report."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import httpx
import pytest
from test_report import OPTIONS, FakePaperless, cents, config, landlord, opened, table  # noqa: F401  (config is a fixture)

from steuer import checks, desk, model, records, report, worker

LINDE, MARKT, GARTEN, HAFEN = OPTIONS[model.OBJEKT]


@pytest.fixture
def settings(config):  # noqa: F811
    return config


def two_years() -> FakePaperless:
    """The landlord, with open documents at every kind of place."""
    p = landlord()
    open_ = {"Prüfstatus": model.PRUEFEN}
    p.add("2024-03-01", "Versicherung", "voriges Jahr", Steuerkategorie="Vermietung Betriebskosten", Objekt=HAFEN,
          Brutto="318.20", Steuerjahr=2024, **open_)  # fmt: skip
    p.add("2025-04-01", "Notariat", "Kauf", Steuerkategorie="Vermietung Anschaffung", Objekt=MARKT, Brutto="1204.70",
          Steuerjahr=2025, **open_)  # fmt: skip
    p.add("2025-04-02", "Tierheim", "Spende offen", Steuerkategorie="Spenden", Brutto="100.00", Steuerjahr=2025,
          **open_)  # fmt: skip
    p.add("2025-04-03", "Scan", "ohne Kategorie", **open_)
    p.add("2024-06-01", "Stadt", "Grundsteuer", Steuerkategorie="Vermietung Betriebskosten", Objekt=LINDE,
          Brutto="400.10", Steuerjahr=2024, Prüfstatus=model.AUTO)  # fmt: skip
    p.add("2024-06-02", "Museum", "Eintritt", Steuerkategorie="Werbungskosten", Brutto="12.35", Steuerjahr=2024,
          Prüfstatus=model.HAND)  # fmt: skip
    return p


def marked(result: dict) -> list[int]:
    """Every open document the page shows at some place."""
    parts = [ids for row in result["properties"] for ids in row["open"].values()]
    parts += [x["open"] for x in (*result["purchase"], *result["outside"])]
    return [id for ids in parts for id in ids] + result["elsewhere"]


def test_every_sum_is_the_one_in_excel(settings):
    p = two_years()
    assert report.write_reports(p, settings) == [2024, 2025]
    for year in (2024, 2025):
        shown = desk.numbers(p, settings, year)
        rental = table(opened(settings, year)["Vermietung"], "Objekt")
        rows = {row["property"] or "Noch ohne Objekt": row for row in shown["properties"]} | {
            "Alle Objekte": shown["total"]
        }
        # The last rows of the sheet are the explanations below the table.
        assert list(rows) == [name for name in rental if rental[name]["Überschuss"] is not None]
        for name, row in rows.items():
            for column in shown["columns"]:
                assert Decimal(row["amounts"][column["name"]]) == cents(rental[name][column["short"]]), (year, name)
            assert Decimal(row["surplus"]) == cents(rental[name]["Überschuss"])
        bought = {name: cents(row["Anschaffung"]) for name, row in rental.items() if row["Anschaffung"]}
        assert bought.pop("Alle Objekte", Decimal(0)) == sum(bought.values())
        assert {x["name"]: Decimal(x["amount"]) for x in shown["purchase"] if x["amount"] != "0.00"} == bought

        overview = {r[0]: r for r in opened(settings, year)["Übersicht"].iter_rows(values_only=True) if r[0]}
        outside = {name: cents(r[1]) for name, r in overview.items() if r[1] and name in model.categories()
                   and not model.categories()[name].rental}  # fmt: skip
        assert {x["name"]: Decimal(x["amount"]) for x in shown["outside"]} == outside | {
            x["name"]: Decimal(0) for x in shown["outside"] if x["amount"] == "0.00"
        }
        earned = sum(cents(x["amount"]) for x in shown["outside"] if x["direction"] == "einnahme")
        assert earned + Decimal(shown["total"]["amounts"]["Vermietung Einnahmen"]) == cents(
            overview["Einnahmen gesamt"][1]
        )


def test_sums_are_text_to_the_cent(settings):
    total = desk.numbers(landlord(), settings, 2025)["total"]
    assert total["amounts"]["Vermietung Einnahmen"] == "42840.00"
    assert total["amounts"]["Vermietung Instandhaltung"] == "4294.71"


@pytest.mark.parametrize("year", [2025, 2024])
def test_every_open_document_is_marked_exactly_once(settings, year):
    p = two_years()
    result = desk.numbers(p, settings, year)
    status = [d["id"] for d in p.documents if p.values(d)[model.STATUS] == model.PRUEFEN]
    assert sorted(marked(result)) == sorted(status)
    assert result["open"] == len(status) == 7


def test_marks_stand_where_the_document_would_count(settings):
    p = two_years()
    ids = {d["title"]: d["id"] for d in p.documents}
    result = desk.numbers(p, settings, 2025)
    marks = {(r["property"], name): i for r in result["properties"] for name, i in r["open"].items()}
    assert marks == {
        (GARTEN, "Vermietung Instandhaltung"): [ids["Neue Klingelanlage"]],
        (None, "Vermietung Instandhaltung"): [ids["Heckenschnitt"]],
    }
    assert {x["name"]: x["open"] for x in result["purchase"]} == {MARKT: [ids["Kauf"]], GARTEN: []}
    assert {x["name"]: x["open"] for x in result["outside"] if x["open"]} == {"Spenden": [ids["Spende offen"]]}
    assert len(result["elsewhere"]) == 3  # "Unklar", no category at all, and the one of 2024

    before = desk.numbers(p, settings, 2024)
    marks = {(r["property"], name): i for r in before["properties"] for name, i in r["open"].items()}
    assert marks == {(HAFEN, "Vermietung Betriebskosten"): [ids["voriges Jahr"]]}


def test_year_is_the_current_one_or_the_latest_with_documents(settings, monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2024, 12, 18)

    monkeypatch.setattr(desk, "date", Today)
    p = two_years()
    assert desk.numbers(p, settings)["year"] == 2024
    assert desk.numbers(p, settings, 1999)["year"] == 2024  # the year the browser remembered lost its documents
    p.documents = [d for d in p.documents if not d["created"].startswith("2024")]
    result = desk.numbers(p, settings)
    assert (result["year"], result["years"]) == (2025, [2025])


def test_empty_archive_shows_every_property_with_zero(settings):
    result = desk.numbers(FakePaperless(), settings)
    assert [row["property"] for row in result["properties"]] == OPTIONS[model.OBJEKT]
    assert result["total"]["surplus"] == "0.00"
    assert (result["open"], result["counted"], result["documents"]) == (0, 0, 0)
    assert result["purchase"] == result["outside"] == result["elsewhere"] == []


# open documents and decisions --------------------------------------------------

KEPT = {"field": 99, "value": "ein eigenes Feld"}


class Archive(FakePaperless):
    """With single documents that can be read and changed, and a list of every change."""

    def __init__(self, source: FakePaperless | None = None):
        super().__init__()
        self.changes: list[dict] = []
        self.before_patch = lambda document: None
        if source:
            self.senders, self.documents = source.senders, source.documents
        for document in self.documents:
            document.setdefault("notes", [])

    def _answer(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")
        if parts[:2] != ["api", "documents"] or len(parts) == 2:
            if query := request.url.params.get("custom_field_query"):
                field, _, option = json.loads(query)
                assert field == model.STATUS
                rows = [d for d in self.documents if {"field": 8, "value": option} in d["custom_fields"]]
                return httpx.Response(200, json={"results": json.loads(json.dumps(rows)), "next": None})
            return super()._answer(request)
        document = next((d for d in self.documents if d["id"] == int(parts[2])), None)
        if document is None:
            return httpx.Response(404)
        if request.method == "PATCH":
            self.changes.append(json.loads(request.content))
            document |= self.changes[-1]
        answer = httpx.Response(200, json=document)
        if request.method == "GET":
            self.before_patch(document)  # what somebody else does between the read and the write
        return answer

    def set(self, id: int, name: str, value) -> None:
        """As if somebody changed it in the archive."""
        document = next(d for d in self.documents if d["id"] == id)
        number = self.fields[name]["id"]
        if name in OPTIONS and value:
            value = self.options(name)[value]
        document["custom_fields"] = [c for c in document["custom_fields"] if c["field"] != number]
        document["custom_fields"].append({"field": number, "value": value})


@pytest.fixture
def archive():
    archive = Archive(two_years())
    for document in archive.documents:
        document["custom_fields"].append(dict(KEPT))
    return archive


def shown(archive, settings, title) -> dict:
    return next(d for d in desk.open_documents(archive, settings)["documents"] if d["title"] == title)


def decide(archive, settings, title, status=model.HAND, **typed):
    document = shown(archive, settings, title)
    seen = document["values"]
    return desk.decide(archive, settings, document["id"], seen, status, seen | typed)


def status_of(archive, id) -> str:
    return archive.values(next(d for d in archive.documents if d["id"] == id))[model.STATUS]


def test_list_has_everything_that_waits(archive, settings):
    result = desk.open_documents(archive, settings)
    numbers = desk.numbers(archive, settings, 2025)
    assert len(result["documents"]) == numbers["open"] == 7
    assert sorted(marked(numbers)) == [d["id"] for d in result["documents"]]
    klingel = shown(archive, settings, "Neue Klingelanlage")
    assert klingel["values"]["property"] == GARTEN and klingel["values"]["type"] == model.RECHNUNG
    assert klingel["link"].endswith(f"/documents/{klingel['id']}/details")
    assert shown(archive, settings, "Kauf")["values"]["gross"] == "1.204,70"
    assert result["properties"] == OPTIONS[model.OBJEKT] and result["types"] == list(model.DOCUMENT_TYPES)
    assert {"name": "Spenden", "rental": False, "counts": True} in result["categories"]
    assert "geheimer Text" not in json.dumps(result), "the text of a document never leaves the archive"


def test_deleted_property_is_not_offered_and_keeps_its_documents(archive, settings, monkeypatch):
    before = {year: desk.numbers(archive, settings, year) for year in (2024, 2025)}
    left = tuple(p for p in model.properties().items if p.name != HAFEN)
    monkeypatch.setattr(model, "properties", lambda path=None: model.Properties((), left))
    assert desk.open_documents(archive, settings)["properties"] == [LINDE, MARKT, GARTEN]
    for year in (2024, 2025):
        after = desk.numbers(archive, settings, year)
        assert sorted(after["properties"], key=str) == sorted(before[year]["properties"], key=str)
        assert after["total"] == before[year]["total"]
    # The open one still shows it, counts there after a click, and the step back works as well.
    assert shown(archive, settings, "voriges Jahr")["values"]["property"] == HAFEN
    result = decide(archive, settings, "voriges Jahr")
    assert result["message"].endswith(f"bei {HAFEN}.")
    undo = result["undo"]
    id = next(d["id"] for d in archive.documents if d["title"] == "voriges Jahr")
    desk.decide(archive, settings, id, undo["seen"], undo["status"], undo["values"])
    assert shown(archive, settings, "voriges Jahr")["values"]["property"] == HAFEN


def test_swapped_names_are_offered_only_when_the_archive_has_them(archive, settings, monkeypatch):
    """Until then each of them leads to the other house."""
    ids = archive.options(model.OBJEKT)
    linde, markt, *others = model.properties().items
    swapped = (replace(linde, name=MARKT, option=ids[LINDE]), replace(markt, name=LINDE, option=ids[MARKT]), *others)
    monkeypatch.setattr(model, "properties", lambda path=None: model.Properties((), swapped))
    assert desk.open_documents(archive, settings)["properties"] == [GARTEN, HAFEN]
    monkeypatch.setitem(OPTIONS, model.OBJEKT, [MARKT, LINDE, GARTEN, HAFEN])
    archive.refresh()
    assert desk.open_documents(archive, settings)["properties"] == [MARKT, LINDE, GARTEN, HAFEN]


LETTER = """Dachdeckerei Beispiel GmbH, Am Werkhof 3, 54321 Beispielhausen
Max Mustermann
Musterweg 1
12345 Musterstadt
Rechnung 2025-118
Bauvorhaben: {}
Gesamtbetrag 1.190,00 EUR"""


@pytest.fixture
def letters(archive, monkeypatch):
    """Open documents without a house. Returns the numbers of those that were asked for their text."""
    asked: list[str] = []
    answer = archive.http._transport.handler

    def listen(request):
        if "content" in request.url.params.get("fields", "") and request.url.path == "/api/documents/":
            asked.append(request.url.params["id__in"])
            wanted = [int(number) for number in asked[-1].split(",")]
            rows = [{"id": d["id"], "content": d["content"]} for d in archive.documents if d["id"] in wanted]
            return httpx.Response(200, json={"results": rows, "next": None})
        return answer(request)

    archive.http = httpx.Client(base_url="http://paperless.test/api/", transport=httpx.MockTransport(listen))
    known = model.properties()
    live = replace(known, own_addresses=("Musterweg 1",))
    monkeypatch.setattr(model, "properties", lambda path=None: live)

    def add(place: str, category="Vermietung Instandhaltung", **values) -> int:
        given = {"Steuerkategorie": category, "Brutto": "1190.00", "Steuerjahr": 2025, "Prüfstatus": model.PRUEFEN}
        number = archive.add("2025-05-02", "Dachdeckerei Beispiel GmbH", f"Dach {place}", **given | values)
        archive.documents[-1] |= {"content": LETTER.format(place), "notes": []}
        return number

    return add, asked


def test_each_unknown_house_is_suggested_once_with_all_its_documents(archive, settings, letters):
    add, asked = letters
    first = add("Bergstraße 7, 12345 Musterstadt")
    add(f"{LINDE}, 12345 Musterstadt")  # known, so it needs no suggestion
    letter = add("Talstraße 9, 12345 Musterstadt", category="Spenden")
    archive.documents[-1]["document_type"] = model.DOCUMENT_TYPES.index("Sonstiges") + 1
    chosen = add("Talstraße 9, 12345 Musterstadt", Objekt=GARTEN)
    second = add("Bergstr. 7, 12345 Musterstadt", category="Handwerker und Haushalt")
    reason = {"id": 1, "note": "Bitte prüfen: Im Text steht Bergstr. 7. Diese Immobilie fehlt in Ihrer Liste."}
    archive.documents[-1]["notes"] = [reason]
    result = desk.open_documents(archive, settings)
    assert result["homeless"] == []
    (hit,) = result["suggestions"]
    assert (hit["address"], hit["place"]) == ("Bergstraße 7", "12345 Musterstadt")
    assert hit["documents"] == [first, second] and hit["line"] == "Bauvorhaben: Bergstraße 7, 12345 Musterstadt"
    (numbers,) = asked
    assert result["told"] == [second], "the card says all there is to say about this one"
    assert not {str(letter), str(chosen)} & set(numbers.split(",")), "nobody needs a house for these"
    assert "Gesamtbetrag" not in json.dumps(result), "only the line with the address leaves the archive"


def test_a_scan_without_line_breaks_shows_only_what_stands_around_the_address(archive, settings, letters):
    add, _ = letters
    add("Bergstraße 7, 12345 Musterstadt")
    text = LETTER.format("Bergstraße 7, 12345 Musterstadt")
    archive.documents[-1]["content"] = text.replace("\n", " ") + " und noch ein Satz" * 30
    (hit,) = desk.open_documents(archive, settings)["suggestions"]
    assert "Bauvorhaben: Bergstraße 7, 12345 Musterstadt" in hit["line"] and len(hit["line"]) < 170
    assert hit["line"].startswith("… ") and hit["line"].endswith(" …")


def test_nothing_is_suggested_without_the_own_address_or_after_a_no(archive, settings, letters, monkeypatch):
    add, _ = letters
    number = add("Bergstraße 7, 12345 Musterstadt")
    known = model.properties()
    monkeypatch.setattr(model, "properties", lambda path=None: replace(known, own_addresses=()))
    result = desk.open_documents(archive, settings)
    assert (result["suggestions"], result["homeless"]) == ([], [number]), "the page asks for the own address"
    monkeypatch.setattr(model, "properties", lambda path=None: replace(known, rejected=("Bergstraße 7",)))
    result = desk.open_documents(archive, settings)
    assert (result["suggestions"], result["homeless"]) == ([], [])


def test_no_text_is_loaded_if_nothing_needs_a_house(archive, settings, letters):
    _, asked = letters
    for document in archive.documents:
        archive.set(document["id"], model.STATUS, model.HAND)
    result = desk.open_documents(archive, settings)
    assert (result["documents"], result["suggestions"], asked) == ([], [], [])


def test_reason_is_the_latest_note_of_the_worker(archive, settings):
    document = next(d for d in archive.documents if d["title"] == "Kauf")
    assert "selbst auf „prüfen“" in shown(archive, settings, "Kauf")["reason"]
    document["notes"] = [
        {"id": 4, "note": worker.NOTE + checks.STATEMENT_REASON},
        {"id": 2, "note": worker.NOTE + "Es steht kein Betrag im Text."},
        {"id": 9, "note": "Anruf beim Notar, kommt noch einmal."},
    ]
    reason = shown(archive, settings, "Kauf")["reason"]
    assert reason.startswith("Abrechnung oder Bescheinigung") and reason.endswith(
        "Bitte Betrag und Steuerjahr ansehen."
    )


def test_decision_changes_type_and_fields_at_once_and_counts(archive, settings):
    before = desk.numbers(archive, settings, 2025)
    id = shown(archive, settings, "Neue Klingelanlage")["id"]
    result = decide(archive, settings, "Neue Klingelanlage", gross="1.000,00", type="Bescheinigung", property=LINDE)
    assert result["message"].endswith(f"zählt jetzt mit: 1.000,00 € bei {LINDE}.") and result["year"] == 2025
    (change,) = archive.changes
    assert change["document_type"] == model.DOCUMENT_TYPES.index("Bescheinigung") + 1
    assert KEPT in change["custom_fields"], "fields of the user stay"
    assert status_of(archive, id) == model.HAND

    after = desk.numbers(archive, settings, 2025)
    assert after["open"] == before["open"] - 1 and id not in marked(after)
    column = "Vermietung Instandhaltung"
    sums = [
        Decimal(next(r for r in n["properties"] if r["property"] == LINDE)["amounts"][column]) for n in (before, after)
    ]
    assert sums[1] - sums[0] == 1000
    assert after["counted"] == before["counted"] + 1


def test_one_step_back_restores_everything(archive, settings):
    def state():
        return [{**d, "custom_fields": sorted(map(str, d["custom_fields"]))} for d in archive.documents]

    for status, typed in ((model.HAND, {"gross": "7", "category": "Spenden", "year": "2024", "type": "Sonstiges",
                                        "number": "X-1"}), (model.ABGELEGT, {})):  # fmt: skip
        before, document = desk.numbers(archive, settings, 2025), shown(archive, settings, "Kauf")
        undo = decide(archive, settings, "Kauf", status, **typed)["undo"]
        assert status_of(archive, document["id"]) == status
        back = desk.decide(archive, settings, document["id"], undo["seen"], undo["status"], undo["values"])
        assert back["message"] == "Notariat steht wieder auf der Liste."
        assert shown(archive, settings, "Kauf") == document
        assert desk.numbers(archive, settings, 2025) == before
    assert state() == state()


def test_step_back_restores_a_missing_type(archive, settings):
    document = next(d for d in archive.documents if d["title"] == "Kauf")
    document["document_type"] = None
    undo = decide(archive, settings, "Kauf", type="Rechnung")["undo"]
    assert document["document_type"] == 1
    desk.decide(archive, settings, document["id"], undo["seen"], undo["status"], undo["values"])
    assert document["document_type"] is None


@pytest.mark.parametrize(
    ("title", "typed", "fields"),
    [
        ("Heckenschnitt", {}, {"property"}),
        ("Kauf", {"gross": ""}, {"gross"}),
        ("Kauf", {"gross": "", "type": "Bescheinigung"}, {"gross"}),
        ("Kauf", {"category": ""}, {"category"}),
        ("Kauf", {"category": model.UNKLAR, "gross": ""}, {"category", "gross"}),
        ("Kauf", {"gross": "1583.40"}, {"gross"}),
        ("Kauf", {"net": "viel", "year": "25"}, {"net", "year"}),
        ("Kauf", {"category": "Gibt es nicht", "type": "Auch nicht"}, {"category", "type"}),
    ],
)
def test_what_is_missing_or_unclear_is_named_and_nothing_is_written(archive, settings, title, typed, fields):
    with pytest.raises(desk.Invalid) as e:
        decide(archive, settings, title, **typed)
    assert e.value.fields.keys() == fields and archive.changes == []


def test_only_filing_needs_nothing(archive, settings):
    result = decide(archive, settings, "Heckenschnitt", model.ABGELEGT)
    assert "zählt nicht mit" in result["message"]


def test_statement_that_counts_nowhere_needs_no_amount(archive, settings):
    result = decide(archive, settings, "Kauf", gross="", type="Sonstiges", category="Nicht steuerrelevant")
    assert "zählt nichts" in result["message"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (model.STATUS, model.HAND),
        (model.STATUS, None),
        (model.BRUTTO, "EUR5.00"),
        (model.NUMMER, "neu"),
        (model.OBJEKT, HAFEN),
    ],
)
@pytest.mark.parametrize("late", [False, True], ids=["before the click", "in the last moment"])
def test_a_document_changed_elsewhere_is_shown_and_not_overwritten(archive, settings, field, value, late):
    document = shown(archive, settings, "Kauf")

    def change(_=None):
        archive.before_patch = lambda document: None
        archive.set(document["id"], field, value)

    if late:
        archive.before_patch = change
    else:
        change()
    with pytest.raises(desk.Conflict) as e:
        desk.decide(archive, settings, document["id"], document["values"], model.HAND, document["values"])
    assert archive.changes == []
    assert e.value.document["id"] == document["id"] and e.value.document["values"] != document["values"]


@pytest.mark.parametrize(("field", "value"), [(model.BRUTTO, "USD100.00"), (model.OBJEKT, "id of a new option")])
def test_value_the_page_cannot_read_does_not_block_a_decision(archive, settings, field, value):
    document = shown(archive, settings, "Kauf")
    stored = next(d for d in archive.documents if d["id"] == document["id"])
    other = [c for c in stored["custom_fields"] if c["field"] != archive.fields[field]["id"]]
    stored["custom_fields"] = [*other, {"field": archive.fields[field]["id"], "value": value}]

    # It is still noticed when somebody changes it in the last moment.
    def change(_):
        archive.before_patch = lambda document: None
        stored["custom_fields"][-1]["value"] = value + "0"

    archive.before_patch = change
    with pytest.raises(desk.Conflict):
        decide(archive, settings, "Kauf", gross="100,00", property=MARKT)
    assert archive.changes == []
    assert "zählt" in decide(archive, settings, "Kauf", gross="100,00", property=MARKT)["message"]
    assert status_of(archive, document["id"]) == model.HAND


def test_deleted_document_and_wrong_steps(archive, settings):
    document = shown(archive, settings, "Kauf")
    for status in (model.AUTO, model.PRUEFEN, "", None):
        with pytest.raises(desk.Conflict):
            desk.decide(archive, settings, document["id"], document["values"], status, document["values"])
    archive.documents = [d for d in archive.documents if d["id"] != document["id"]]
    with pytest.raises(desk.Conflict) as e:
        desk.decide(archive, settings, document["id"], document["values"], model.HAND, document["values"])
    assert e.value.document is None and archive.changes == []


@pytest.mark.parametrize(
    ("text", "value"),
    [
        *(("1.583,40", "1583.40"), ("1583,40", "1583.40"), ("1583", "1583.00"), ("1.583", "1583.00")),
        *((" 1.583,4 € ", "1583.40"), ("-89,00", "-89.00"), ("−89", "-89.00"), ("1.234.567,89 EUR", "1234567.89")),
        *(("1583.40", None), ("1.58", None), ("1,583.40", None), ("1,583", None), ("12.34,5", None)),
        *(("zwölf", None), ("", None), ("1.583,40,1", None), ("--5", None)),
    ],
)
def test_amounts_as_people_write_them(text, value):
    assert desk.amount(text) == (Decimal(value) if value else None)


def test_credit_note_is_announced_as_it_counts(archive, settings):
    result = decide(archive, settings, "Kauf", type="Gutschrift", category="Vermietung Instandhaltung")
    assert "-1.204,70 €" in result["message"]
    record = next(r for r in records.read(archive, settings) if r.title == "Kauf")
    assert records.signed(record) == Decimal("-1204.70")


def test_pictures_are_only_kinds_a_browser_draws(monkeypatch):
    archive, kinds = Archive(), {"preview": "text/html", "thumb": "image/webp"}
    monkeypatch.setattr(archive, "file", lambda path: (kinds[path.split("/")[2]], b"x"))
    assert desk.picture(archive, 5, small=False) is None
    assert desk.picture(archive, 5, small=True) == ("image/webp", b"x")
    for bad in ("image/svg+xml", "application/xhtml+xml", ""):
        kinds["preview"] = bad
        assert desk.picture(archive, 5, small=False) is None
