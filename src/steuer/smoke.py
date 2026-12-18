"""`steuer smoke`: sends the made-up documents from tests/fixtures through a TEST installation and compares every value.

It shows how well a model reads, and it guards the two promises that matter: nothing wrong ever counts in a sum, and
nobody has to look at papers that need no look. All documents are invented, so their names may appear on screen.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import hashlib
import json
import re
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import httpx

from . import chat_setup, checks, doctor, hardware, model, provision, wizard, worker
from .paperless import Paperless
from .settings import ROOT, Settings, load

FIXTURES = ROOT / "tests" / "fixtures"
TEST_PROJECT = "steuer-"  # "steuer" and "steuer2" are real archives
PAUSE = 15  # seconds between two looks at the archive
ARRIVE, READ = 10, 20  # minutes without any progress before giving up; a large model may need minutes per page

# Keys in erwartet.json and their names in the archive
FIELDS = {
    "typ": "Dokumenttyp",
    "kategorie": model.KATEGORIE,
    "objekt": model.OBJEKT,
    "absender": "Absender",
    "datum": "Datum",
    "jahr": model.JAHR,
    "nummer": model.NUMMER,
    "brutto": model.BRUTTO,
    "netto": model.NETTO,
    "mwst": model.MWST,
    "status": model.STATUS,
}


@dataclass(frozen=True)
class Beleg:
    expected: dict[str, Any]  # its entry in erwartet.json
    name: str
    data: bytes
    checksum: str


def register(commands) -> None:
    parser = commands.add_parser("smoke", help="nur zum Testen: erfundene Belege durch eine Test-Installation schicken")
    parser.add_argument("--model", help="anderes Modell zum Lesen, nur für diesen Durchlauf")
    parser.add_argument("--chat", action="store_true", help="danach auch zehn Fragen an den Chat stellen")
    parser.add_argument("--yes", action="store_true", help="Testbelege vom letzten Mal ohne Nachfrage löschen")
    parser.set_defaults(run=_run)


def _run(args) -> int:
    try:
        return smoke(load(), args.model, args.chat, args.yes)
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen.")
    except httpx.HTTPError as e:
        print(f"\nEin Dienst antwortet nicht ({type(e).__name__}). Was fehlt, zeigt: uv run steuer doctor")
    except (RuntimeError, OSError) as e:  # includes PaperlessError and TimeoutError
        print(f"\nDas hat nicht geklappt: {e}")
    return 1


def smoke(settings: Settings, model_name: str | None, chat: bool, yes: bool) -> int:
    belege = load_belege()
    known = {b.checksum for b in belege}
    check_settings(settings, known)
    if model_name:
        check_model(settings, model_name)
    admin, client = provision.admin(settings), worker.connect(settings)
    if client is None or not clear(admin, known, yes):
        return 1

    started = time.monotonic()
    try:
        if model_name:
            restart_reader(model_name)
        send(belege, settings, admin, client, known)
        wait_until_read(settings, admin, client, known)
    finally:
        if model_name:
            restart_reader(None)

    archive = read(admin)
    pairs = [(b.expected, archive.get(b.checksum)) for b in belege]
    result: dict[str, Any] = {
        "modell": model_name or settings["READ_MODEL"],
        "minuten": round((time.monotonic() - started) / 60, 1),
        "fremd": len(archive.keys() - known),
        **evaluate(pairs),
    }
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{re.sub(r'[^\w.-]', '_', result['modell'])}.json"
    path = settings.data_dir / "smoke" / name
    show(result)
    save(path, result)  # before the chat, which can still fail
    print(f"Alles zum Vergleichen mit einem anderen Modell: {path}")
    if chat:
        result["chat"] = ask_all(settings, pairs)
        save(path, result)
    return 0 if result["bestanden"] else 1


def save(path: Path, result: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str) + "\n", "utf-8", newline="\n")


# the test documents ----------------------------------------------------------


def load_belege(folder: Path = FIXTURES) -> list[Beleg]:
    result = []
    for entry in json.loads((folder / "erwartet.json").read_text("utf-8")):
        name, data = entry["datei"], (folder / "belege" / entry["datei"]).read_bytes()
        if entry["art"] == "eml":
            name, data = attachment(data)
        result.append(Beleg(entry, name, data, hashlib.sha256(data).hexdigest()))
    return result


def attachment(mail: bytes) -> tuple[str, bytes]:
    """The mail rule archives only the attachment, and Paperless would not read it inside an .eml file."""
    part = next(email.message_from_bytes(mail, policy=email.policy.default).iter_attachments())
    return part.get_filename(), part.get_content()


# safety: never touch a real archive ------------------------------------------


def check_settings(settings: Settings, known: set[str]) -> None:
    """Everything that can be refused without contacting any service."""
    if not settings["COMPOSE_PROJECT_NAME"].startswith(TEST_PROJECT):
        raise RuntimeError(
            "Das ist keine Test-Installation, es wurde nichts verändert.\n"
            "Testbelege gehören nie in ein echtes Archiv. Eine Test-Installation anlegen:\n"
            "uv run python scripts/testprojekt.py up --apps"
        )
    if model.properties() != model.properties(FIXTURES / "objekte.yaml"):
        raise RuntimeError(
            "In dieser Installation stehen nicht die Test-Immobilien, deshalb würde fast alles als falsch gelten.\n"
            "Bitte die Test-Installation noch einmal starten:\n"
            "uv run python scripts/testprojekt.py up --apps"
        )
    inbox = settings.dir("INBOX_DIR")
    if any(hashlib.sha256(f.read_bytes()).hexdigest() not in known for f in inbox.rglob("*") if f.is_file()):
        raise RuntimeError("Im Eingangsordner liegen Dateien, die keine Testbelege sind. Es wurde nichts verändert.")


def check_model(settings: Settings, name: str) -> None:
    entry = hardware.installed(settings).get(hardware.full_name(name))
    if hardware.is_cloud(name, entry):
        raise RuntimeError("Dieses Modell läuft auf fremden Rechnern. Bitte ein lokales Modell nehmen.")
    if entry is None:
        raise RuntimeError(f"Das Modell {name} ist nicht installiert. Laden mit: ollama pull {name}")


def clear(admin: Paperless, known: set[str], yes: bool) -> bool:
    """Remove the documents of an earlier run, because Paperless takes every file only once. False: not wanted."""
    documents, trash = list(admin.all("documents/", fields="id,versions")), list(admin.all("trash/"))
    if any(checksum(d) not in known for d in [*documents, *trash]):
        raise RuntimeError(
            "Im Archiv oder in seinem Papierkorb liegen Dokumente, die keine Testbelege sind. Es wurde nichts "
            "verändert.\nBitte eine leere Test-Installation nehmen."
        )
    if not documents and not trash:
        return True
    if not yes and not wizard.yes("Die Testbelege vom letzten Mal löschen und alle neu lesen?", default=False):
        print("Es wurde nichts verändert.")
        return False
    for document in documents:  # only the ones checked above
        admin.delete(f"documents/{document['id']}/")
    admin.post("trash/", {"action": "empty", "documents": [d["id"] for d in [*documents, *trash]]})
    return True


def checksum(document: dict) -> str | None:
    """SHA-256 of the file as it came in. The archived copy of a document has another one."""
    return next((v["checksum"] for v in document.get("versions") or () if v["is_root"]), None)


# the run ---------------------------------------------------------------------


def restart_reader(model_name: str | None) -> None:
    """With a name, READ_MODEL is replaced for this start only. Without, the reader is back to .env."""
    args = ["up", "-d", "--no-deps", "--force-recreate", "leser"]
    if not model_name:
        done = doctor.compose(*args)
    else:
        with tempfile.TemporaryDirectory() as folder:
            extra = Path(folder) / "modell.env"
            extra.write_text(f"READ_MODEL='{model_name}'\n", "utf-8")
            done = doctor.compose("--env-file", str(extra), *args)  # the last file wins
    if done.returncode:
        raise RuntimeError("Der Belegleser ließ sich nicht neu starten. Die Meldung von Docker steht darüber.")


def send(belege: list[Beleg], settings: Settings, admin: Paperless, client: Paperless, known: set[str]) -> None:
    """Each document takes its own way in. Imported files and mail attachments go through the API."""

    def arrived() -> int:
        return len(read(admin).keys() & known)

    dropped = [b for b in belege if b.expected["eingang"] == "drop"]
    print(f"{len(dropped)} Belege kommen in den Eingangsordner, {len(belege) - len(dropped)} über die Schnittstelle.")
    # Paperless remembers what it has taken for five minutes, so the same files in the same place can stay there.
    inbox = settings.dir("INBOX_DIR") / f"{datetime.now():%H%M%S}"
    inbox.mkdir(parents=True, exist_ok=True)
    for beleg in dropped:
        part = inbox / f"{beleg.name}.part"  # Paperless ignores it until it is complete
        part.write_bytes(beleg.data)
        part.replace(inbox / beleg.name)
    # The second scan of an invoice has to come after the first: the later one is the duplicate.
    wait(arrived, len(dropped), ARRIVE)
    with tempfile.TemporaryDirectory() as folder:
        for beleg in belege:
            if beleg not in dropped:
                file = Path(folder) / beleg.name
                file.write_bytes(beleg.data)
                client.upload(file)
    if not wait(arrived, len(belege), ARRIVE):
        print("Nicht alle Belege sind im Archiv angekommen. Es geht mit den anderen weiter.")
    with contextlib.suppress(OSError):  # a document that did not arrive stays visible
        inbox.rmdir()


def wait_until_read(settings: Settings, admin: Paperless, client: Paperless, known: set[str]) -> None:
    def finished() -> int:
        worker.cycle(client, settings)  # prints how many are still waiting
        return sum(done(d) for key, d in read(admin).items() if key in known)

    if not wait(finished, len(read(admin).keys() & known), READ):
        print(f"Seit {READ} Minuten wurde nichts mehr fertig. Läuft der Belegleser? Das zeigt: uv run steuer doctor")


def wait(count: Callable[[], int], goal: int, minutes: float) -> bool:
    """False if the number has not changed for so many minutes."""
    last, since = -1, time.monotonic()
    while (now := count()) < goal:
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since > minutes * 60:
            return False
        time.sleep(PAUSE)
    return True


def read(admin: Paperless) -> dict[str | None, dict[str, Any]]:
    """What the archive knows about every document, by checksum and with the keys of erwartet.json."""
    senders, types, tags = (
        {x["id"]: x["name"] for x in admin.all(path)} for path in ("correspondents/", "document_types/", "tags/")
    )
    admin.refresh()
    result = {}
    fields = "id,created,correspondent,document_type,tags,custom_fields,versions"
    for document in admin.all("documents/", fields=fields, ordering="id"):
        values = admin.values(document)
        result[checksum(document)] = {
            "id": document["id"],
            "tags": {tags.get(t) for t in document["tags"]},
            "typ": types.get(document["document_type"]),
            "absender": senders.get(document["correspondent"]),
            "datum": document["created"][:10],
            **{key: values[name] for key, name in FIELDS.items() if name in values},
        }
    return result


def done(actual: dict) -> bool:
    return model.TAG_READ not in actual["tags"] and (bool(actual["status"]) or model.TAG_EXCEL in actual["tags"])


# the comparison --------------------------------------------------------------


def evaluate(pairs: list[tuple[dict, dict | None]]) -> dict[str, Any]:
    """Compare each document with its entry. `None`: the document is not in the archive."""
    rows, rates = [], {key: [0, 0] for key in FIELDS}
    for expected, actual in pairs:
        row: dict[str, Any] = {"datei": expected["datei"], "abweichungen": {}, "verstoesse": []}
        rows.append(row)
        if expected["typ"]:  # a spreadsheet has no values to read
            for rate in rates.values():
                rate[1] += 1  # a missing document counts as wrong, so that two runs can be compared
        if actual is None or not done(actual):
            row["verstoesse"].append("nicht im Archiv angekommen" if actual is None else "nicht fertig gelesen")
            continue
        wrong = [key for key in FIELDS if not same(key, expected, actual)]
        row["abweichungen"] = {key: {"erwartet": expected[key], "gelesen": actual[key]} for key in wrong}
        row["verstoesse"] = violations(expected, actual, wrong)
        if expected["typ"]:
            for key, rate in rates.items():
                rate[0] += key not in wrong
    return {"bestanden": not any(r["verstoesse"] for r in rows), "quoten": rates, "belege": rows}


def same(key: str, expected: dict, actual: dict) -> bool:
    want, got = expected[key], actual[key]
    if key == "status":
        return got in want
    if key in ("datum", "jahr") and want is None:
        return True  # Paperless gives every document a date, and the year follows from it
    if key == "absender":
        return same_sender(want, got)
    if key in ("brutto", "netto", "mwst"):
        return same_amount(key, expected, got)
    if key == "nummer":
        return " ".join((want or "").split()) == " ".join((got or "").split())
    return want == got


def same_amount(key: str, expected: dict, got: Decimal | None) -> bool:
    """The type decides about the sign, not the amount. Without VAT, net may be empty or the same as gross."""
    if expected[key] is not None:
        return got is not None and abs(got) == Decimal(expected[key])
    return not got or (key == "netto" and expected["mwst"] is None and same_amount("brutto", expected, got))


LEGAL_FORMS = {"gmbh", "mbh", "ag", "kg", "ohg", "gbr", "ug", "co", "ek", "ev", "ltd", "e", "k", "v"}


def same_sender(want: str | None, got: str | None) -> bool:
    """Legal forms, additions such as a department and small reading errors do not matter."""
    one, two = (
        [word for word in re.findall(r"[a-z0-9]+", checks.fold(name or "")) if word not in LEGAL_FORMS]
        for name in (want, got)
    )
    if not one or not two:
        return one == two
    if set(one) <= set(two) or set(two) <= set(one):
        return True
    return SequenceMatcher(None, " ".join(one), " ".join(two)).ratio() > 0.9


def violations(expected: dict, actual: dict, wrong: list[str]) -> list[str]:
    """What must never happen, whichever model reads."""
    status = actual["status"]
    if status == model.AUTO:
        if bad := [FIELDS[key] for key in ("brutto", "kategorie", "objekt") if key in wrong]:
            return [f"„{model.AUTO}“, obwohl falsch gelesen: {', '.join(bad)}"]
        if expected["status"] == [model.PRUEFEN]:
            return [f"„{model.AUTO}“, obwohl ein Mensch draufschauen muss"]
    if status == model.PRUEFEN and expected["typ"] not in model.INVOICE_TYPES and status not in expected["status"]:
        return [f"„{model.PRUEFEN}“, obwohl es hier nichts zu prüfen gibt"]
    # Rental statements are "prüfen" until a person has confirmed them. Filed without a word, costs would be missing.
    if status == model.ABGELEGT and status not in expected["status"]:
        return [f"„{model.ABGELEGT}“, obwohl der Betrag sonst ohne Hinweis in den Summen fehlt"]
    return []


def show(result: dict) -> None:
    width = max(len(row["datei"]) for row in result["belege"])
    print(f"\n{'Beleg':{width}}  Abweichung")
    for row in result["belege"]:
        notes = [f"!! {v}" for v in row["verstoesse"]]
        notes += [
            f"{FIELDS[key]}: {_plain(d['gelesen'])} statt {_plain(d['erwartet'])}"
            for key, d in row["abweichungen"].items()
        ]
        print(f"{row['datei']:{width}}  {'; '.join(notes) or 'keine'}")
    print(f"\nRichtig gelesen mit {result['modell']} in {result['minuten']} Minuten:")
    for key, (right, total) in result["quoten"].items():
        print(f"  {FIELDS[key]:16} {right:3} von {total}")
    if result["fremd"]:
        print(f"Inzwischen liegen {result['fremd']} Dokumente im Archiv, die keine Testbelege sind.")
    failed = sum(bool(row["verstoesse"]) for row in result["belege"])
    print("\nBestanden." if not failed else f"\nNicht bestanden: {failed} Belege mit !! in der Liste.")


def _plain(value: Any) -> str:
    if isinstance(value, list):
        return " oder ".join(map(_plain, value))
    return "leer" if value in (None, "") else str(value)


# questions to the chat -------------------------------------------------------

# Expected sums come from erwartet.json, so they follow the documents.
SUM_QUESTIONS: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "Wie hoch waren 2025 die Betriebskosten für die Lindenstraße 12?",
        {"jahr": 2025, "kategorie": "Vermietung Betriebskosten", "objekt": "Lindenstraße 12"},
    ),
    (
        "Wie viel habe ich 2025 für Instandhaltung in der Goethestraße 8 ausgegeben?",
        {"jahr": 2025, "kategorie": "Vermietung Instandhaltung", "objekt": "Goethestraße 8"},
    ),
    (
        "Wie viel habe ich 2025 für meine Selbstständigkeit ausgegeben?",
        {"jahr": 2025, "kategorie": "Selbstständigkeit Ausgaben"},
    ),
    ("Wie hoch waren 2025 meine Krankheitskosten?", {"jahr": 2025, "kategorie": "Krankheitskosten"}),
    (
        "Wie viel habe ich 2025 an die Firma Aufzug Beispiel Service gezahlt?",
        {"jahr": 2025, "absender": "Aufzug Beispiel Service GmbH"},
    ),
)
# Every pattern has to be in the answer. The facts stand in config/steuerwerte.yaml with their paragraphs.
TAX_QUESTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Wie lange muss ich eine Rechnung aus dem Jahr 2025 aufbewahren?", (r"\b(?:8|acht)[\s-]+(?:Jahre|jährig)",)),
    (
        "Ich kaufe 2025 einen Drucker für meine Selbstständigkeit. Bis zu welchem Nettopreis darf ich ihn sofort "
        "ganz abziehen?",
        (r"\b800\b",),
    ),
    (
        "Bekomme ich für Handwerker in einer vermieteten Wohnung die Steuerermäßigung nach § 35a EStG?",
        (r"\b(?:nein|nicht|kein\w*)\b", r"Werbungskosten|eigene\w*\s+(?:Haushalt|Zuhause)"),
    ),
    (
        "Ich habe 2025 ein Haus zum Vermieten gekauft und renoviere es. Ab welcher Grenze muss ich die Kosten "
        "abschreiben?",
        (r"\b15[\s-]?(?:%|Prozent)", r"\b(?:3|drei)[\s-]+Jahre"),
    ),
    (
        "Wie viel darf ich 2025 für einen Tag im Homeoffice abziehen, und wie viel höchstens im Jahr?",
        (r"\b6(?:,00)?\s?(?:€|Euro)", r"\b1\.?260\b"),
    ),
)


def ask_all(settings: Settings, pairs: list[tuple[dict, dict | None]]) -> list[dict[str, Any]]:
    print("\nFragen an den Chat:")
    chat_setup.run(settings)  # the assistant as it is in this folder now, with the properties of the test
    chat = Chat(settings)
    questions: list[tuple[str, tuple[str, ...] | None]] = []
    for question, wanted in SUM_QUESTIONS:
        total, stored = sums(wanted, pairs)
        # The chat can only be as good as the values in the archive.
        questions.append((question, (amount_pattern(total),) if total == stored else None))
    results = []
    for question, facts in [*questions, *TAX_QUESTIONS]:
        if facts:
            results.append(chat.check(question, facts))
        else:
            results.append({"frage": question, "ergebnis": "nicht gewertet, dazu wurden Belege falsch gelesen"})
        print(f"  {question}\n    {results[-1]['ergebnis']}", flush=True)
    return results


def sums(wanted: dict[str, Any], pairs: list[tuple[dict, dict | None]]) -> tuple[Decimal, Decimal]:
    """The sum of the documents that count: as it should be, and as the archive has it."""
    total = stored = Decimal(0)
    for expected, actual in pairs:
        if actual is None or actual["status"] not in model.COUNTED:
            continue
        if all(same(key, wanted, expected) for key in wanted):
            total += _signed(expected)
        if all(same(key, wanted, actual) for key in wanted):
            stored += _signed(actual)
    return total, stored


def _signed(beleg: dict) -> Decimal:
    """A credit note lowers the sum, whichever sign is stored."""
    amount = Decimal(beleg["brutto"] or 0)
    return -abs(amount) if beleg["typ"] == model.GUTSCHRIFT else amount


def amount_pattern(amount: Decimal) -> str:
    """Finds 1584.49 written as 1.584,49 or 1584,49, and 145.00 also as 145."""
    whole, cents = f"{abs(amount):,.2f}".split(".")
    end = r"(?:,00)?(?![.,]?\d)" if cents == "00" else rf",{cents}(?!\d)"
    return r"(?<![\d.,])" + whole.replace(",", r"\.?") + end


class Chat:
    """Asks like the web page does. Open WebUI runs the tools only for a streamed answer that belongs to a chat."""

    def __init__(self, settings: Settings, timeout: float = 600):
        self.timeout = timeout
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{settings['PORT_CHAT']}", timeout=120, trust_env=False)
        login = {"email": chat_setup.EMAIL, "password": settings["ADMIN_PASSWORD"]}
        self.http.headers["Authorization"] = f"Bearer {self.call('POST', 'v1/auths/signin', login)['token']}"

    def call(self, method: str, path: str, data: dict | None = None) -> Any:
        answer = self.http.request(method, f"/api/{path}", json=data)
        if answer.is_error:
            raise RuntimeError(f"Der Chat antwortet mit Fehler {answer.status_code} auf {path.split('/')[1]}.")
        return answer.json()

    def check(self, question: str, facts: tuple[str, ...]) -> dict[str, Any]:
        """Every pattern in `facts` has to be in the answer, and the model must have looked it up."""
        result: dict[str, Any] = {"frage": question, "erwartet": facts}
        try:
            answer, tools = self.ask(question)
        except (httpx.HTTPError, RuntimeError, TimeoutError) as e:  # the other questions still count
            text = str(e) if isinstance(e, RuntimeError) else type(e).__name__
            return result | {"ergebnis": f"keine Antwort: {text}"}
        missing = [fact for fact in facts if not re.search(fact, answer, re.IGNORECASE)]
        verdict = f"falsch, es fehlt: {' und '.join(missing)}" if missing else "richtig"
        if not tools:
            verdict = f"falsch, ohne Werkzeug beantwortet (Inhalt: {verdict})"
        return result | {"ergebnis": verdict, "werkzeuge": tools, "antwort": answer}

    def ask(self, question: str) -> tuple[str, list[str]]:
        """The answer, and the names of the tools the model has used."""
        own, reply = str(uuid.uuid4()), str(uuid.uuid4())
        message = {"role": "user", "content": question}
        about = {"id": own, "parentId": None, "timestamp": int(time.time()), "models": [chat_setup.ID]}
        body = {
            "model": chat_setup.ID,
            "stream": True,
            "messages": [message],
            "tool_ids": [chat_setup.ID],
            "id": reply,
            "parent_id": None,
            "session_id": str(uuid.uuid4()),
            "user_message": message | about,
        }
        chat_id = self.call("POST", "chat/completions", body)["chat_id"]
        try:
            end = time.monotonic() + self.timeout
            while time.monotonic() < end:
                saved = self.call("GET", f"v1/chats/{chat_id}")["chat"]["history"]["messages"].get(reply) or {}
                if saved.get("error"):
                    raise RuntimeError("Der Chat hat die Antwort mit einem Fehler abgebrochen.")
                if saved.get("done"):
                    return answer_of(saved)
                time.sleep(2)
            raise TimeoutError
        finally:
            self.call("DELETE", f"v1/chats/{chat_id}")


def answer_of(message: dict) -> tuple[str, list[str]]:
    items = message.get("output") or []
    tools = [item["name"] for item in items if item.get("type") == "function_call"]
    parts = [c.get("text") or "" for i in items if i.get("type") == "message" for c in i.get("content") or ()]
    return "\n".join(parts).strip() or message.get("content") or "", tools
