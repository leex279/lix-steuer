"""The smoke test decides whether a model may read invoices. Here a made-up archive with a made-up reader answers."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from steuer import model, smoke
from steuer.model import ABGELEGT, AUTO, PRUEFEN
from steuer.settings import Settings

BELEGE = smoke.load_belege()
READER_TAG, EXCEL_TAG = 1, 2


class FakeArchive:
    """Paperless as far as `smoke` needs it, and a reader that takes one document per round.

    `mistakes` changes what is read: file name in the manifest -> values. "lost" and "stuck" name documents that never
    arrive or are never finished.
    """

    def __init__(self, inbox):
        self.inbox, self.documents, self.trash, self.calls = inbox, [], [], []
        self.mistakes, self.lost, self.stuck = {}, set(), set()

    def add(self, data: bytes) -> None:
        beleg = next((b for b in BELEGE if b.data == data), None)
        if beleg and beleg.expected["datei"] in self.lost:
            return
        original = hashlib.sha256(data).hexdigest()
        versions = [{"is_root": False, "checksum": "copy"}, {"is_root": True, "checksum": original}]
        number = 1 + max((d["id"] for d in [*self.documents, *self.trash]), default=0)
        empty = {"created": "2026-01-01", "correspondent": None, "document_type": None, "custom_fields": {}}
        self.documents.append({"id": number, "versions": versions, "tags": [READER_TAG], "beleg": beleg} | empty)

    def read_one(self) -> None:
        """What reader and worker do together."""
        for d in self.documents:
            entry = d["beleg"].expected
            if READER_TAG not in d["tags"] or entry["datei"] in self.stuck:
                continue
            d["tags"] = [EXCEL_TAG] if entry["art"] == "xlsx" else []
            got = entry | {"status": entry["status"][0]} | self.mistakes.get(entry["datei"], {})
            d["created"] = got["datum"] or "2026-01-01"
            d["correspondent"], d["document_type"] = got["absender"], got["typ"]
            d["custom_fields"] = {smoke.FIELDS[k]: got[k] for k in smoke.FIELDS}
            return

    # the interface of Paperless
    def all(self, path, **_):
        if path == "documents/":
            for file in sorted(self.inbox.rglob("*")):
                if file.is_file() and file.suffix != ".part":
                    self.add(file.read_bytes())
                    file.unlink()
            return list(self.documents)
        if path == "trash/":
            return list(self.trash)
        if path == "tags/":
            return [{"id": READER_TAG, "name": model.TAG_READ}, {"id": EXCEL_TAG, "name": model.TAG_EXCEL}]
        key = {"correspondents/": "correspondent", "document_types/": "document_type"}[path]
        return [{"id": d[key], "name": d[key]} for d in self.documents if d[key]]

    def values(self, document):
        raw = dict.fromkeys(model.FIELDS) | document["custom_fields"]
        money = (model.BRUTTO, model.NETTO, model.MWST)
        return {k: Decimal(raw[k]) if k in money and raw[k] else raw[k] for k in model.FIELDS}

    def refresh(self):
        pass

    def upload(self, file, **_):
        self.calls.append(f"upload {file.name}")
        self.add(file.read_bytes())

    def delete(self, path):
        number = int(path.split("/")[1])
        self.trash += [d for d in self.documents if d["id"] == number]
        self.documents = [d for d in self.documents if d["id"] != number]
        self.calls.append("delete")

    def post(self, path, data):
        assert (path, data["action"]) == ("trash/", "empty")
        self.trash = [d for d in self.trash if d["id"] not in data["documents"]]


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "eingang").mkdir()
    folders = {"INBOX_DIR": str(tmp_path / "eingang"), "DATA_DIR": str(tmp_path / "data")}
    return Settings(
        folders | {"COMPOSE_PROJECT_NAME": "steuer-test", "ADMIN_PASSWORD": "geheim", "READ_MODEL": "klein"}
    )


@pytest.fixture
def archive(settings, monkeypatch):
    fake, houses = FakeArchive(settings.dir("INBOX_DIR")), model.properties(smoke.FIXTURES / "objekte.yaml")
    monkeypatch.setattr(smoke.provision, "admin", lambda _: fake)
    monkeypatch.setattr(smoke.worker, "connect", lambda _: fake)
    monkeypatch.setattr(smoke.worker, "cycle", lambda *_: fake.read_one())
    monkeypatch.setattr(model, "properties", lambda path=None: houses)
    for name in ("PAUSE", "ARRIVE", "READ"):
        monkeypatch.setattr(smoke, name, 0)
    return fake


def start(settings, model_name=None, chat=False, yes=True) -> int:
    return smoke.smoke(settings, model_name, chat, yes)


def saved(settings) -> dict:
    return json.loads(next((settings.data_dir / "smoke").glob("*.json")).read_text("utf-8"))


def row(settings, name: str) -> dict:
    return next(r for r in saved(settings)["belege"] if r["datei"].startswith(name))


# the whole run ---------------------------------------------------------------


def test_everything_read_correctly(settings, archive, capsys):
    assert start(settings) == 0
    assert "Bestanden." in capsys.readouterr().out
    result = saved(settings)
    assert [r["datei"] for r in result["belege"] if r["abweichungen"]] == []
    assert result["modell"] == "klein"
    assert all(right == total == len(BELEGE) - 1 for right, total in result["quoten"].values())


def test_every_document_takes_its_way_in(settings, archive):
    start(settings)
    uploads = [c for c in archive.calls if c.startswith("upload")]
    assert [u.rsplit(".", 1)[1] for u in uploads] == ["pdf", "xlsx", "pdf"]  # second scan, spreadsheet, mail attachment
    ids = {d["beleg"].expected["datei"][:2]: d["id"] for d in archive.documents}
    assert ids["38"] > ids["01"], "the duplicate has to come after the first copy"


# file, what was read instead, and whether the run may still pass
JUDGED = [
    ("01-rechnung-dachdeckerei.pdf", {"brutto": "2303.00"}, False),
    ("01-rechnung-dachdeckerei.pdf", {"brutto": None}, False),
    ("01-rechnung-dachdeckerei.pdf", {"kategorie": "Vermietung Betriebskosten"}, False),
    ("01-rechnung-dachdeckerei.pdf", {"objekt": "Lindenstraße 12"}, False),
    ("01-rechnung-dachdeckerei.pdf", {"brutto": "2303.00", "status": PRUEFEN}, True),
    ("01-rechnung-dachdeckerei.pdf", {"netto": "1.00", "absender": "Jemand", "datum": "2025-03-15"}, True),
    ("03-rechnung-sanitaer.pdf", {"objekt": "Lindenstraße 12"}, False),
    ("38-Scan_20250402_0917.pdf", {"status": AUTO}, False),
    ("39-rechnung-bodenleger.pdf", {"status": AUTO}, False),
    ("30-entgeltabrechnung.pdf", {"status": PRUEFEN}, False),
    ("32-schreiben-tiefbauamt.pdf", {"status": PRUEFEN}, False),
    ("21-jahresabrechnung-weg.pdf", {"status": PRUEFEN}, True),
]


@pytest.mark.parametrize("name, mistake, passes", JUDGED)
def test_only_dangerous_mistakes_fail_the_run(settings, archive, capsys, name, mistake, passes):
    archive.mistakes[name] = mistake
    assert start(settings) == (0 if passes else 1)
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith(name))
    assert ("!!" in line) is not passes
    expected = next(b.expected for b in BELEGE if b.expected["datei"] == name)
    wrong = {k for k, v in mistake.items() if k != "status" or v not in expected["status"]}
    assert row(settings, name)["abweichungen"].keys() == wrong


def test_documents_that_do_not_arrive_or_finish_fail_the_run(settings, archive, capsys):
    """Otherwise a reader that is switched off would pass."""
    archive.lost, archive.stuck = {"05-rechnung-maler.pdf"}, {"07-rechnung-schornsteinfeger.pdf"}
    assert start(settings) == 1
    assert row(settings, "05")["verstoesse"] == ["nicht im Archiv angekommen"]
    assert row(settings, "07")["verstoesse"] == ["nicht fertig gelesen"]
    assert saved(settings)["quoten"]["brutto"] == [len(BELEGE) - 3, len(BELEGE) - 1]


# safety ----------------------------------------------------------------------


def foreign_document(settings, archive):
    archive.add(b"a real invoice")


def foreign_document_in_the_trash(settings, archive):
    archive.add(b"a real invoice")
    archive.trash, archive.documents = archive.documents, []


def foreign_file_in_the_drop_folder(settings, archive):
    (settings.dir("INBOX_DIR") / "echt.pdf").write_bytes(b"a real invoice")


@pytest.mark.parametrize(
    "prepare",
    [foreign_document, foreign_document_in_the_trash, foreign_file_in_the_drop_folder],
    ids=lambda f: f.__name__,
)
def test_foreign_documents_stop_the_run(settings, archive, prepare):
    prepare(settings, archive)
    before = len(archive.documents), len(archive.trash), len(list(archive.inbox.iterdir()))
    with pytest.raises(RuntimeError, match="keine Testbelege"):
        start(settings)
    assert (len(archive.documents), len(archive.trash), len(list(archive.inbox.iterdir()))) == before
    assert archive.calls == []


@pytest.mark.parametrize("name", ["steuer", "steuer2", ""])
def test_a_real_installation_is_never_contacted(settings, monkeypatch, name):
    monkeypatch.setattr(smoke.provision, "admin", lambda _: pytest.fail("contacted the archive"))
    with pytest.raises(RuntimeError, match="keine Test-Installation"):
        start(Settings(settings.values | {"COMPOSE_PROJECT_NAME": name}))


def test_other_properties_stop_the_run(settings, archive, monkeypatch):
    own = model.Properties((), (model.Property("Hauptstraße 1", ("Hauptstraße 1",), "", ()),))
    monkeypatch.setattr(model, "properties", lambda path=None: archive if path else own)
    with pytest.raises(RuntimeError, match="Test-Immobilien"):
        start(settings)


def test_documents_of_the_last_run_are_deleted_only_after_a_yes(settings, archive, monkeypatch):
    start(settings)
    archive.calls.clear()
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert start(settings, yes=False) == 1
    assert archive.calls == [] and len(archive.documents) == len(BELEGE)

    monkeypatch.setattr("builtins.input", lambda _: "j")
    assert start(settings, yes=False) == 0
    assert archive.calls.count("delete") == len(BELEGE) and archive.trash == []


# another model ---------------------------------------------------------------


@pytest.fixture
def compose(monkeypatch):
    """Records every start of the reader with the content of the additional settings file."""
    calls = []

    def run(*args):
        extra = Path(args[1]).read_text("utf-8") if args[0] == "--env-file" else ""
        calls.append((extra.strip(), args[-1]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(smoke.doctor, "compose", run)
    monkeypatch.setattr(smoke.hardware, "installed", lambda _: {"gross:9b": {}, "fremd:latest": {"remote_host": "x"}})
    return calls


def test_other_model_is_used_for_this_run_only(settings, archive, compose):
    assert start(settings, model_name="gross:9b") == 0
    assert compose == [("READ_MODEL='gross:9b'", "leser"), ("", "leser")]
    assert saved(settings)["modell"] == "gross:9b"


def test_reader_gets_its_own_model_back_after_a_failure(settings, archive, compose, monkeypatch):
    monkeypatch.setattr(smoke.worker, "cycle", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        start(settings, model_name="gross:9b")
    assert compose[-1] == ("", "leser")


@pytest.mark.parametrize("name", ["gross:9b-cloud", "fremd", "fehlt:1b"])
def test_cloud_and_missing_models_are_refused(settings, archive, compose, name):
    with pytest.raises(RuntimeError):
        start(settings, model_name=name)
    assert compose == [] and archive.documents == []


# comparing -------------------------------------------------------------------


@pytest.mark.parametrize(
    "want, got, equal",
    [
        ("Dachdeckerei Muster GmbH", "Dachdeckerei Muster", True),
        ("Fensterbau Exempel GmbH & Co. KG", "FENSTERBAU EXEMPEL", True),
        ("Schornsteinfegermeister Kai Kehrmuster", "Kai Kehrmuster", True),
        ("Stadt Musterstadt", "Stadt Musterstadt, Steueramt", True),
        ("Rollladenbau Testmann", "Rolladenbau Testmann", True),
        ("Stadt Musterstadt", "Stadtwerke Musterstadt GmbH", False),
        ("Dachdeckerei Muster GmbH", "Max Mustermann", False),
        ("Dachdeckerei Muster GmbH", None, False),
        (None, "Max Mustermann", False),
        (None, None, True),
    ],
)
def test_senders_are_compared_tolerantly(want, got, equal):
    assert smoke.same_sender(want, got) is equal


NO_VAT = {"brutto": "145.00", "netto": None, "mwst": None}
WITH_VAT = {"brutto": "119.00", "netto": "100.00", "mwst": "19.00"}


@pytest.mark.parametrize(
    "expected, key, got, equal",
    [
        (WITH_VAT, "brutto", "119.00", True),
        (WITH_VAT, "brutto", "-119.00", True),  # credit note
        (WITH_VAT, "brutto", "119.01", False),
        (WITH_VAT, "netto", None, False),
        (NO_VAT, "mwst", None, True),
        (NO_VAT, "mwst", "0.00", True),
        (NO_VAT, "mwst", "23.15", False),
        (NO_VAT, "netto", "145.00", True),
        (NO_VAT, "netto", "121.85", False),
        (dict.fromkeys(WITH_VAT), "brutto", "690.00", False),
    ],
)
def test_amounts_are_compared_strictly(expected, key, got, equal):
    assert smoke.same(key, expected, {key: Decimal(got) if got else None}) is equal


# chat ------------------------------------------------------------------------


def pairs(**mistakes):
    """Every document as the manifest wants it, read correctly except for `mistakes`."""
    result = []
    for b in BELEGE:
        got = b.expected | {"status": b.expected["status"][0]} | mistakes.get(f"n{b.expected['datei'][:2]}", {})
        result.append((b.expected, got | {"brutto": Decimal(got["brutto"]) if got["brutto"] else None}))
    return result


def test_sums_follow_the_documents_that_count():
    wanted = {"jahr": 2025, "kategorie": "Vermietung Instandhaltung", "objekt": "Goethestraße 8"}
    everything, stored = smoke.sums(wanted, pairs())
    assert everything == stored
    without = smoke.sums(wanted, pairs(n11={"status": PRUEFEN}))[0]
    assert everything - without == Decimal("8972.60")
    assert smoke.sums(wanted, pairs(n37={"status": ABGELEGT}))[0] - everything == Decimal("119.00")  # the credit note
    assert smoke.sums(wanted, pairs(n01={"kategorie": "Spenden"})) == (everything, everything - Decimal("2740.57"))


def test_every_question_has_documents():
    totals = [smoke.sums(wanted, pairs())[0] for _, wanted in smoke.SUM_QUESTIONS]
    assert len(set(totals)) == 5 and min(totals) > 0
    assert len(smoke.TAX_QUESTIONS) == 5


@pytest.mark.parametrize(
    "amount, answer, found",
    [
        ("1584.49", "Du hast 1.584,49 € ausgegeben.", True),
        ("1584.49", "Es sind 1584,49 Euro.", True),
        ("1584.49", "Es sind 11.584,49 Euro.", False),
        ("1584.49", "Es sind 1.584,94 Euro.", False),
        ("145.00", "Es sind 145 Euro.", True),
        ("145.00", "Es sind 145,00 €.", True),
        ("145.00", "Es sind 145,50 €.", False),
        ("145.00", "Es sind 445,00 €.", False),
    ],
)
def test_amount_in_an_answer(amount, answer, found):
    assert bool(re.search(smoke.amount_pattern(Decimal(amount)), answer)) is found


def test_checked_tax_values_contain_the_expected_facts():
    """An assistant that repeats the checked value word for word must pass."""
    path = smoke.ROOT / "config" / "steuerwerte.yaml"
    values = [w["wert"] for w in yaml.safe_load(path.read_text("utf-8"))["werte"] if 2025 in w["gilt"]]
    for question, facts in smoke.TAX_QUESTIONS:
        assert any(all(re.search(f, " ".join(v.split()), re.I) for f in facts) for v in values), question


@pytest.fixture
def web(monkeypatch):
    """Open WebUI 0.14.2 as far as a question needs it. `answers` maps a word in the question to text and tool."""
    state = SimpleNamespace(answers={}, deleted=[], questions=[])

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/")
        if path == "v1/auths/signin":
            return httpx.Response(200, json={"token": "t"})
        assert request.headers["Authorization"] == "Bearer t"
        if path == "chat/completions":
            body = json.loads(request.content)
            state.questions.append(body["messages"][0]["content"])
            state.reply = body["id"]
            return httpx.Response(200, json={"status": True, "chat_id": "c1"})
        if request.method == "DELETE":
            state.deleted.append(path)
            return httpx.Response(200, json=True)
        text, tool = next((a for w, a in state.answers.items() if w in state.questions[-1]), ("Weiß nicht.", "summen"))
        if text is None:
            message = {"done": True, "error": {"content": "kaputt"}}
        else:
            used = [{"type": "function_call", "name": tool}] if tool else []
            said = {"type": "message", "content": [{"type": "output_text", "text": text}]}
            message = {"done": True, "output": [*used, said]}
        return httpx.Response(200, json={"chat": {"history": {"messages": {state.reply: message}}}})

    monkeypatch.setattr(smoke.chat_setup, "run", lambda _: None)
    real = httpx.Client
    monkeypatch.setattr(
        smoke.httpx, "Client", lambda base_url, **_: real(base_url=base_url, transport=httpx.MockTransport(handle))
    )
    return state


def test_questions_to_the_chat(settings, archive, web):
    web.answers = {
        "Betriebskosten": ("Das waren 145,00 € für die Lindenstraße 12.", "summen"),
        "Krankheitskosten": ("Das waren 266,54 €.", None),
        "Aufzug": (None, None),
        "aufbewahren": ("Rechnungen aus 2025 musst du 8 Jahre aufbewahren.", "steuerrecht_fragen"),
        "Drucker": ("Bis 1.000 Euro netto.", "steuerrecht_fragen"),
    }
    archive.mistakes["35-invoice-example-cloud.pdf"] = {"brutto": "197.11", "status": AUTO}
    assert start(settings, chat=True) == 1
    results = {r["frage"]: r["ergebnis"] for r in saved(settings)["chat"]}
    assert len(results) == 10

    def result(word: str) -> str:
        return next(v for k, v in results.items() if word in k)

    assert result("Betriebskosten") == "richtig"
    assert result("Krankheitskosten").startswith("falsch, ohne Werkzeug")
    assert result("Aufzug").startswith("keine Antwort")
    assert result("Selbstständigkeit ausgegeben").startswith("nicht gewertet")
    assert result("aufbewahren") == "richtig"
    assert result("Drucker").startswith("falsch")
    assert len(web.questions) == 9 == len(web.deleted), "no test chat may stay in the list of the person"
