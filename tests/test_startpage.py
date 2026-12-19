"""The start page with a real server on a free port: who may ask, what is answered, and how it starts and ends."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from PIL import Image

from steuer import desk, doctor, jobs, properties, settings, starter, startpage
from steuer.paperless import PaperlessError
from steuer.settings import ROOT, Settings
from steuer.startpage import ROUTES, TAKEN, WEB, Page, Route, Server

KEY = "ein-ausgedachter-schluessel-fuer-tests"
NAME = "Steuer Musterstadt"
SECRET = "geheim Kontoauszug Musterbank D:/Belege/Lindenstraße"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def install(tmp_path, monkeypatch):
    """A made-up installation. No test may touch the page, the desktop or the files of a real one."""
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    folders = {"ARCHIVE_DIR": "archiv", "INBOX_DIR": "eingang", "REPORT_DIR": "berichte", "BACKUP_DIR": "sicherung"}
    values = {key: str(tmp_path / name) for key, name in folders.items()}
    values |= {"DATA_DIR": str(tmp_path / "data"), "START_KEY": KEY, "PORT_START": str(free_port()), "APP_NAME": NAME}
    settings.save(values)
    for name in (*folders.values(), "data"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(doctor, "lines", lambda s: iter([doctor.Line(True, "Alles gut.", "ordner")]))
    return settings.load()


@pytest.fixture
def server(install):
    running = Server(Page(install))
    thread = threading.Thread(target=running.serve_forever, args=[0.02], daemon=True)
    thread.start()
    yield running
    running.shutdown()
    running.server_close()


def ask(server, method, path, body=None, **headers):
    """One request exactly as given, also with a wrong host or a path that a real client would clean up."""
    port = server.page.port
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    given = {"Host": f"127.0.0.1:{port}", "X-Schluessel": KEY} | {k.replace("_", "-"): v for k, v in headers.items()}
    connection.request(method, path, body, {k: v for k, v in given.items() if v is not None})
    answer = connection.getresponse()
    answer.body = answer.read()
    connection.close()
    return answer


def example(route: Route) -> str:
    return re.sub(r"{\w+}", "1", route.path)


# who may ask -------------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: f"{r.method} {r.path}")
def test_no_route_answers_without_the_right_key(server, monkeypatch, route):
    monkeypatch.setattr(startpage, "ROUTES", [Route(r.method, r.path, lambda call: pytest.fail("ran")) for r in ROUTES])
    for wrong in (None, "", "falsch", KEY[:-1], KEY + "x", "schlüssel"):
        answer = ask(server, route.method, example(route), b"{}", X_Schluessel=wrong and wrong.encode())
        assert answer.status == 401 and NAME not in answer.body.decode()
    answer = ask(server, route.method, f"{example(route)}?schluessel={KEY}", b"{}", X_Schluessel=None)
    assert answer.status == 401, "the key counts only in its header"


def test_unknown_addresses_give_nothing(server):
    assert ask(server, "GET", "/api/gibt-es-nicht", X_Schluessel=None).status == 401
    assert ask(server, "GET", "/api/gibt-es-nicht").status == 404
    for path in ("/../.env", "/..%2f.env", "/web/app.js", "/app.js/", "/index.html", "/ping", "/ping?n="):
        assert ask(server, "GET", path).status == 404, path
    assert ask(server, "DELETE", "/api/stand").status == 501


def test_other_hosts_are_refused_and_localhost_is_sent_to_the_right_address(server):
    port = server.page.port
    for host in (
        "steuer.example",
        f"steuer.example:{port}",
        "127.0.0.1",
        "127.0.0.1:1",
        f"host.docker.internal:{port}",
    ):
        for path in ("/", "/app.js", "/ping?n=1", "/api/stand"):
            assert ask(server, "GET", path, Host=host).status == 403
    answer = ask(server, "GET", "/", Host=f"localhost:{port}")
    assert (answer.status, answer.headers["Location"]) == (302, f"http://127.0.0.1:{port}/")
    assert ask(server, "GET", "/api/stand", Host=f"localhost:{port}").status == 403


def test_another_web_page_gets_no_permission(server):
    asked = {"Origin": "http://127.0.0.1:9", "Access_Control_Request_Headers": "x-schluessel"}
    for method in ("OPTIONS", "GET"):
        answer = ask(server, method, "/api/stand", **asked)
        assert not [name for name in answer.headers if name.lower().startswith("access-control")]
    assert ask(server, "OPTIONS", "/api/stand", **asked).status == 501


def test_server_listens_on_this_pc_only(server):
    assert server.socket.getsockname()[0] == "127.0.0.1"


def test_every_answer_has_the_rules_for_the_browser(server):
    for path in ("/", "/app.js", "/api/stand", "/nichts"):
        headers = ask(server, "GET", path).headers
        rules = dict(part.split(" ", 1) for part in headers["Content-Security-Policy"].split("; "))
        assert rules["default-src"] == "'self'" and rules["frame-src"] == "blob:"
        assert rules["frame-ancestors"] == rules["form-action"] == rules["object-src"] == "'none'"
        assert (headers["Cache-Control"], headers["X-Content-Type-Options"]) == ("no-store", "nosniff")


# the static page ---------------------------------------------------------------


def test_static_files_contain_nothing_of_this_installation(server):
    for path in ("/", "/app.js", "/style.css", "/logo"):
        answer = ask(server, "GET", path, X_Schluessel=None)
        assert answer.status == 200 and KEY.encode() not in answer.body and NAME.encode() not in answer.body
    state = json.loads(ask(server, "GET", "/api/stand").body)
    assert (state["name"], state["version"]) == (
        NAME,
        tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"],
    )


def test_text_of_strangers_cannot_become_markup():
    script, html = (WEB / "app.js").read_text("utf-8"), (WEB / "index.html").read_text("utf-8")
    for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval", "srcdoc", "DOMParser"):
        assert word not in script, word
    assert not re.search(r"\son\w+=|\sstyle=|<style|<script(?! src=)|https?://", html), "the browser would refuse it"


def test_own_logo_replaces_the_neutral_one(install, tmp_path):
    neutral = (WEB / "logo.png").read_bytes()
    assert Page(install).files["/logo"] == ("image/png", neutral)
    (tmp_path / "logo.svg").write_text("<svg/>")
    settings.save({"APP_LOGO": str(tmp_path / "logo.svg")})
    assert Page(settings.load()).files["/logo"] == ("image/svg+xml", b"<svg/>")
    (tmp_path / "logo.svg").unlink()
    assert Page(settings.load()).files["/logo"] == ("image/png", neutral)


# errors ------------------------------------------------------------------------


def test_errors_are_counted_without_what_they_say(server, monkeypatch, capfd):
    def broken(call):
        raise KeyError(SECRET)

    def told(call):
        raise RuntimeError("Bitte das Laufwerk anschließen.")

    monkeypatch.setattr(
        startpage, "ROUTES", [Route("GET", "/api/a/{id}", broken), Route("GET", "/api/b", told), *ROUTES]
    )
    answer = ask(server, "GET", "/api/a/Kontoauszug?name=Musterbank")
    assert answer.status == 500 and "nicht geklappt" in answer.body.decode()
    told_answer = ask(server, "GET", "/api/b")
    assert told_answer.status == 500 and "Laufwerk" in told_answer.body.decode()
    listed = json.loads(ask(server, "GET", "/api/fehler").body)
    assert listed["count"] == 2
    assert [(e["route"], e["type"]) for e in listed["last"]] == [
        ("/api/a/{id}", "KeyError"),
        ("/api/b", "RuntimeError"),
    ]
    everything = answer.body.decode() + json.dumps(listed) + "".join(capfd.readouterr())
    for word in SECRET.split():
        assert word not in everything


def test_refused_requests_are_no_errors(server):
    for body in (b"[1]", b"{", b"\xff"):
        with pytest.raises(startpage.Refused):
            startpage.Call(server.page, None, {}, {}, startpage.Body(__import__("io").BytesIO(body), len(body))).json()
    assert server.page.error_count == 0


# checks ------------------------------------------------------------------------


def test_checks_run_in_the_background_one_at_a_time(server, monkeypatch):
    go, runs = threading.Event(), []

    def lines(s):
        runs.append(1)
        assert go.wait(10)
        yield doctor.Line(False, "Docker Desktop läuft nicht.", "docker")

    monkeypatch.setattr(doctor, "lines", lines)
    for _ in range(3):
        state = json.loads(ask(server, "POST", "/api/stand").body)["checks"]
        assert state["running"] and state["time"] is None
    go.set()
    state = wait_for(lambda: finished(server))
    assert state["lines"] == [{"ok": False, "text": "Docker Desktop läuft nicht.", "check": "docker"}]
    assert len(runs) == 1


def test_a_check_that_breaks_is_shown(server, monkeypatch):
    def lines(s):
        yield doctor.Line(True, "Alles gut.", "ordner")
        raise ValueError(SECRET)

    monkeypatch.setattr(doctor, "lines", lines)
    ask(server, "POST", "/api/stand")
    (line,) = wait_for(lambda: finished(server))["lines"]
    assert not line["ok"] and "ValueError" in line["text"] and "geheim" not in line["text"]
    assert server.page.error_count == 1


def finished(server):
    state = json.loads(ask(server, "GET", "/api/stand").body)["checks"]
    return None if state["running"] else state


def wait_for(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


# dropped files and folders -----------------------------------------------------


class Archive:
    """Takes uploads and remembers what they were. A file with the content "kaputt" is refused at once."""

    def __init__(self):
        self.files, self.tasks = [], {}

    def by_name(self, path):
        return {"Excel": {"id": 7}}

    def upload(self, path, **form):
        self.files.append((path, path.read_bytes(), form))
        if path.read_bytes() == b"kaputt":
            raise PaperlessError(400, "POST", "documents/post_document/")
        if path.read_bytes() == b"aus":
            raise PaperlessError(502, "POST", "documents/post_document/")
        return "aufgabe-1"

    def get(self, path, **params):
        return {"root_id": 5}


@pytest.fixture
def archive(monkeypatch):
    archive = Archive()
    monkeypatch.setattr(startpage, "Paperless", lambda *args: archive)
    settings.save({"WORKER_TOKEN": "t"})
    return archive


def drop(server, name, content=b"inhalt", **headers):
    answer = ask(server, "POST", f"/api/belege?name={quote(name)}", content, **headers)
    return answer.status, json.loads(answer.body)


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("Rechnung März.pdf", "Rechnung März.pdf"),
        ("..\\..\\x.pdf", "x.pdf"),
        ("../../../x.pdf", "x.pdf"),
        ("C:\\Windows\\x.pdf", "x.pdf"),
        ("a:b<c>?.PDF", "a_b_c__.PDF"),
        ("nul.pdf", "Beleg.pdf"),
        ("x" * 300 + ".pdf", "x" * 120 + ".pdf"),
        (" tabelle.xlsx ", "tabelle.xlsx"),
    ],
)
def test_dropped_file_stays_in_its_folder_and_leaves_nothing(server, archive, install, name, stored):
    assert drop(server, name) == (200, {"name": stored})
    ((path, content, form),) = archive.files
    assert (path.name, content) == (stored, b"inhalt")
    assert path.parent.parent == install.data_dir / "hochladen"
    assert form == ({"tags": 7} if stored.endswith(".xlsx") else {})
    assert list((install.data_dir / "hochladen").iterdir()) == []


def test_files_that_do_not_fit_are_explained_and_not_stored(server, archive, install, monkeypatch):
    for name, hint in (("a.zip", "entpacken"), ("a.eml", "Anhang"), ("a.exe", "Art von Datei"), ("", "Art von Datei")):
        status, body = drop(server, name)
        assert status == 415 and hint in body["error"], name
    assert drop(server, "a.pdf", b"")[0] == 400
    monkeypatch.setattr(startpage, "MAX_UPLOAD", 5)
    assert drop(server, "a.pdf", b"123456")[0] == 413
    assert archive.files == [] and not (install.data_dir / "hochladen").exists()


def test_copy_is_gone_after_an_error_too(server, archive, install):
    assert drop(server, "a.pdf", b"kaputt")[0] == 415
    assert drop(server, "a.pdf", b"aus")[0] == 500
    assert len(archive.files) == 2 and list((install.data_dir / "hochladen").iterdir()) == []


def test_several_windows_share_one_look_at_the_way_of_the_documents(server, archive, monkeypatch):
    looks = []
    monkeypatch.setattr(startpage.pipeline, "look", lambda *given: looks.append(given) or {"items": [len(looks)]})
    answers = [json.loads(ask(server, "GET", "/api/unterwegs").body) for _ in range(3)]
    assert answers == [{"items": [1]}] * 3
    server.page.looked -= startpage.LOOK + 1
    assert json.loads(ask(server, "GET", "/api/unterwegs").body) == {"items": [2]}


def test_the_archive_is_asked_in_full_only_if_something_has_happened(server, archive, monkeypatch):
    looks, state = [], {"items": [], "mark": 1}
    monkeypatch.setattr(startpage.pipeline, "look", lambda *_: looks.append(1) or {"items": state["items"]})
    monkeypatch.setattr(startpage.pipeline, "mark", lambda *_: state["mark"])

    def after(**change):
        state.update(change)
        before = len(looks)
        for _ in range(3):
            server.page.looked = float("-inf")
            ask(server, "GET", "/api/unterwegs")
        return len(looks) - before

    assert after() == 2, "the first one, and one with a mark from before it"
    assert after() == 0
    assert after(mark=2) == 1
    assert after(mark=None) == 3, "the archive does not answer"
    assert after(mark=3, items=["a"]) == 3, "something is on its way"


# decisions ---------------------------------------------------------------------


def decision(**more) -> str:
    return json.dumps({"status": "von Hand geprüft", "seen": {"gross": "1,00"}, "values": {"gross": "2,00"}} | more)


def test_decision_is_passed_on_with_every_field(server, archive, monkeypatch):
    calls = []
    monkeypatch.setattr(startpage.desk, "decide", lambda *given: calls.append(given[2:]) or {"message": "gut"})
    answer = ask(server, "POST", "/api/belege/17", decision())
    assert (answer.status, json.loads(answer.body)) == (200, {"message": "gut"})
    ((id, seen, status, values),) = calls
    assert (id, status, seen["gross"], values["gross"], values["property"]) == (
        17,
        "von Hand geprüft",
        "1,00",
        "2,00",
        "",
    )
    for bad in (decision(seen=None), decision(values={"gross": 5}), decision(values=["gross"]), "[]", "kein json"):
        assert ask(server, "POST", "/api/belege/17", bad).status == 400
    assert ask(server, "POST", "/api/belege/x", decision()).status == 404
    assert len(calls) == 1


def test_refused_decisions_say_why(server, archive, monkeypatch):
    def answer_to(error):
        def fail(*given):
            raise error

        monkeypatch.setattr(startpage.desk, "decide", fail)
        answer = ask(server, "POST", "/api/belege/17", decision())
        return answer.status, json.loads(answer.body)

    status, body = answer_to(desk.Invalid({"gross": "Der Betrag fehlt."}))
    assert status == 422 and body["fields"] == {"gross": "Der Betrag fehlt."}
    status, body = answer_to(desk.Conflict({"values": {"status": "prüfen"}}))
    assert status == 409 and "neuen Angaben" in body["error"] and body["document"]["values"]["status"] == "prüfen"
    status, body = answer_to(desk.Conflict({"values": {"status": "nur abgelegt"}}))
    assert status == 409 and "„nur abgelegt“" in body["error"]
    status, body = answer_to(desk.Conflict(None))
    assert status == 409 and body["document"] is None and "nicht mehr" in body["error"]


def test_pictures_come_with_the_rules_for_the_browser(server, archive, monkeypatch):
    monkeypatch.setattr(archive, "file", lambda path: seen.append(path) or kinds[path.split("/")[2]], raising=False)
    seen, kinds = [], {"preview": ("application/pdf", b"%PDF-1"), "thumb": ("image/webp", b"bild")}
    answer = ask(server, "GET", "/api/belege/17/bild")
    assert (answer.status, answer.body, answer.getheader("Content-Type")) == (200, b"%PDF-1", "application/pdf")
    assert answer.getheader("X-Content-Type-Options") == "nosniff"
    kinds["preview"] = ("text/html", b"<script>")
    answer = ask(server, "GET", "/api/belege/17/bild")
    assert answer.status == 415 and b"script" not in answer.body
    assert ask(server, "GET", "/api/belege/17/bild?klein=1").body == b"bild"
    assert seen == ["documents/17/preview/", "documents/17/preview/", "documents/17/thumb/"]
    assert ask(server, "GET", "/api/belege/..%2f..%2fusers/bild").status == 404

    def deleted(path):
        raise PaperlessError(404, "GET", path)

    monkeypatch.setattr(archive, "file", deleted)
    answer = ask(server, "GET", "/api/belege/17/bild")
    assert answer.status == 404 and "nicht mehr" in json.loads(answer.body)["error"]
    assert server.page.error_count == 0, "nothing is wrong with the page"


# everyday tasks ----------------------------------------------------------------


@pytest.fixture
def tasks(server, monkeypatch):
    """Nothing is started. The calls are kept."""
    calls = []
    monkeypatch.setattr(jobs.Jobs, "_run", lambda self, job: calls.append((job.name, job.folder)))
    return calls


def send(server, path, **data):
    answer = ask(server, "POST", path, json.dumps(data))
    return answer.status, json.loads(answer.body)


def test_only_known_tasks_with_a_full_folder_start(server, tasks):
    for bad in ({"name": "up"}, {"name": ["sichern"]}, {}, {"name": "--go"}):
        assert send(server, "/api/auftrag", **bad)[0] == 400
    for folder in ("Belege", "..\\Belege", 'D:\\a" --go'):
        assert send(server, "/api/auftrag", name="import", folder=folder)[0] == 422
    assert tasks == []
    status, body = send(server, "/api/auftrag", name="vorschau", folder='"D:\\Alte Belege\\"')
    assert status == 200 and body["current"] == "vorschau"
    assert tasks == [("vorschau", "D:\\Alte Belege")]
    status, body = send(server, "/api/auftrag", name="sichern")
    assert status == 409 and "die Vorschau" in body["error"]
    assert send(server, "/api/auftrag/anhalten")[0] == 409
    # The page waits for its task, also when a start wants to renew it.
    assert ask(server, "POST", "/api/beenden").status == 409 and not server.page.ending
    assert not startpage.stop(settings.load())


def test_no_decision_while_documents_are_checked_again(server, archive, tasks, monkeypatch):
    monkeypatch.setattr(startpage.desk, "decide", lambda *given: pytest.fail("decided"))
    monkeypatch.setattr(jobs.Jobs, "judging", lambda self: True)
    answer = ask(server, "POST", "/api/belege/17", decision())
    assert answer.status == 409 and "noch einmal geprüft" in json.loads(answer.body)["error"]


@pytest.fixture
def houses(tmp_path):
    settings.save({"CONFIG_DIR": str(tmp_path)})
    old = {"eigene_adressen": ["Musterweg 1"], "objekte": [{"name": "Lindenstraße 12", "notiz": "bleibt"}]}
    properties.write(tmp_path / "objekte.yaml", old)
    assert properties.file() == tmp_path / "objekte.yaml"
    return lambda: properties.read(properties.file())["objekte"]


class HouseArchive:
    """Knows the choices of "Objekt" and how many documents have each. With `down` it fails in this way."""

    def __init__(self):
        self.choices, self.documents, self.down = {LINDE: "id-linde"}, {"id-linde": 9}, None

    def options(self, field):
        if self.down:
            raise self.down
        return dict(self.choices)

    def get(self, path, custom_field_query, **params):
        field, _, option = json.loads(custom_field_query)
        assert (path, field) == ("documents/", "Objekt")
        return {"count": self.documents.get(option, 0)}


@pytest.fixture
def house_archive(monkeypatch):
    archive = HouseArchive()
    monkeypatch.setattr(startpage, "Paperless", lambda *args: archive)
    settings.save({"WORKER_TOKEN": "t"})
    return archive


LINDE = "Lindenstraße 12"
SEEN = {"name": LINDE, "addresses": [LINDE], "place": "", "numbers": []}


def listed(server) -> dict:
    return json.loads(ask(server, "GET", "/api/immobilien").body)


def test_new_property_is_saved_by_the_rules_of_the_dialog_and_applied(server, houses, house_archive, tasks):
    new = {"name": "Bergstraße 7", "addresses": [], "place": "12345 Musterstadt", "numbers": ["DL-000111", "0012345"]}
    for wrong, field in (
        ({"name": " "}, "name"),
        ({"name": "lindenstraße 12"}, "name"),
        ({"numbers": ["DL-000111", "123"]}, "numbers"),
        ({"addresses": ["Am Markt"]}, "addresses"),
        ({"addresses": ["Bergstraße 7", "Musterweg 1"]}, "addresses"),  # the own home
    ):
        status, body = send(server, "/api/immobilien", entry=new | wrong)
        assert status == 422 and body["fields"].keys() == {field}, wrong
        assert body.get("confirm", False) == (wrong == {"addresses": ["Am Markt"]})
    assert len(houses()) == 1 and tasks == []

    status, body = send(server, "/api/immobilien", seen=None, entry=new)
    assert status == 200 and body == {
        "own": ["Musterweg 1"],
        "properties": [SEEN | {"documents": 9}, new | {"addresses": ["Bergstraße 7"], "documents": 0}],
    }
    assert tasks == [("uebernehmen", "")]
    # Once more while the first one is being applied. An address without a number only after a second click.
    altbau = {"name": "Altbau", "addresses": [" Am Markt; Am Markt 3 ", "Am Markt 3"], "place": "", "numbers": [" "]}
    assert send(server, "/api/immobilien", entry=altbau, confirmed=True)[0] == 200
    assert houses()[2] == {"name": "Altbau", "adressen": ["Am Markt", "Am Markt 3"]}
    assert server.page.jobs.waiting and len(tasks) == 1


def test_everything_about_a_property_can_be_changed(server, houses, house_archive, tasks, install):
    connections = install.data_dir / "worker" / "excel-verbindungen.json"
    connections.parent.mkdir()
    connections.write_text(json.dumps([{"file": "Linde.xlsx", "properties": [LINDE]}]), "utf-8")
    full = {"name": LINDE, "addresses": [LINDE, "Lindenstraße 12a"], "place": "12345 Musterstadt",
            "numbers": ["DL-000111", "KD-7788"]}  # fmt: skip
    # `seen` is exactly what the page got, with the number of documents.
    status, body = send(server, "/api/immobilien", seen=listed(server)["properties"][0], entry=full)
    assert status == 200 and body["properties"] == [full | {"documents": 9}]
    assert houses()[0].items() >= {"notiz": "bleibt", "kennungen": ["DL-000111", "KD-7788"]}.items()
    assert "archiv" not in houses()[0] and json.loads(connections.read_text("utf-8"))[0]["properties"] == [LINDE]

    less = {"name": "Haus am Park", "addresses": [LINDE], "place": "", "numbers": ["KD-7788"]}
    status, body = send(server, "/api/immobilien", seen=full, entry=less)
    assert status == 200 and body["properties"] == [less | {"documents": 9}], "found by its id, not by its name"
    assert houses() == [
        {"name": "Haus am Park", "notiz": "bleibt", "adressen": [LINDE], "kennungen": ["KD-7788"], "archiv": "id-linde"}
    ]
    assert json.loads(connections.read_text("utf-8")) == [{"file": "Linde.xlsx", "properties": ["Haus am Park"]}]
    # Again before the archive knows the new name, and without asking once more for what was there before.
    again = less | {"name": "Altbau", "addresses": ["Am Markt"]}
    assert send(server, "/api/immobilien", seen=less, entry=again)[1]["confirm"]
    assert send(server, "/api/immobilien", seen=less, entry=again, confirmed=True)[0] == 200
    assert send(server, "/api/immobilien", seen=again, entry=again | {"numbers": []})[0] == 200
    assert houses() == [{"name": "Altbau", "notiz": "bleibt", "adressen": ["Am Markt"], "archiv": "id-linde"}]
    assert len(tasks) == 1 and server.page.jobs.waiting


@pytest.mark.parametrize("path", ["/api/immobilien", "/api/immobilien/loeschen"])
def test_a_property_changed_meanwhile_is_shown_and_stays(server, houses, house_archive, tasks, path):
    old = SEEN | {"numbers": ["KD-7788"]}
    before = houses()
    status, body = send(server, path, seen=old, entry=old | {"name": "Haus am Park"})
    assert status == 409 and "inzwischen" in body["error"]
    assert (body["own"], body["properties"]) == (["Musterweg 1"], [SEEN | {"documents": 9}])
    assert houses() == before and tasks == []


def test_part_of_a_property_changes_nothing(server, houses, house_archive, tasks):
    before = properties.file().read_bytes()
    for wrong in (
        *({key: value for key, value in SEEN.items() if key != missing} for missing in SEEN),
        SEEN | {"numbers": "KD-7788"},
        SEEN | {"numbers": [7788123]},
        SEEN | {"name": None},
        {},
        [],
        None,
    ):
        assert send(server, "/api/immobilien", seen=SEEN, entry=wrong)[0] == 400, wrong
        assert send(server, "/api/immobilien/loeschen", seen=wrong)[0] == 400, wrong
        if wrong is not None:  # then it is a new one
            assert send(server, "/api/immobilien", seen=wrong, entry=SEEN)[0] == 400, wrong
    for wrong in ({}, {"own": []}, {"seen": ["Musterweg 1"]}, {"seen": ["Musterweg 1"], "own": "Musterweg 2"}):
        assert send(server, "/api/eigene-adresse", **wrong)[0] == 400, wrong
    assert properties.file().read_bytes() == before and tasks == []


@pytest.mark.parametrize("error", [None, httpx.ConnectError("x"), PaperlessError(502, "GET", "custom_fields/")])
def test_without_the_archive_only_a_new_name_has_to_wait(server, houses, house_archive, tasks, error):
    house_archive.down = error
    if not error:
        settings.save({"WORKER_TOKEN": ""})  # not set up yet
    assert listed(server)["properties"] == [SEEN | {"documents": None}]
    more = SEEN | {"numbers": ["KD-7788"]}
    status, body = send(server, "/api/immobilien", seen=SEEN, entry=more | {"name": "Haus am Park"})
    assert status == 422 and "antwortet gerade nicht" in body["fields"]["name"] and tasks == []
    assert send(server, "/api/immobilien", seen=SEEN, entry=more)[0] == 200
    assert send(server, "/api/immobilien/loeschen", seen=more)[0] == 200
    assert houses() == [] and server.page.error_count == 0


def test_name_of_a_deleted_property_with_documents_is_taken(server, houses, house_archive, tasks):
    """Otherwise its documents and those of the renamed one would stand under the same name."""
    house_archive.choices |= {"Am Markt 3": "id-markt", "Rosenweg 3": "id-rose"}
    house_archive.documents |= {"id-markt": 2}
    status, body = send(server, "/api/immobilien", seen=SEEN, entry=SEEN | {"name": "Am Markt 3"})
    assert status == 422 and "gelöschten Immobilie" in body["fields"]["name"]
    # As a new property it gets them back.
    assert send(server, "/api/immobilien", entry=SEEN | {"name": "Am Markt 3"})[1]["properties"][1]["documents"] == 2
    assert send(server, "/api/immobilien", seen=SEEN, entry=SEEN | {"name": "Rosenweg 3"})[0] == 200
    # This name is free in the list, and the archive will give it up as soon as the change is applied.
    markt = SEEN | {"name": "Am Markt 3"}
    assert send(server, "/api/immobilien", seen=markt, entry=markt | {"name": LINDE})[0] == 200
    assert [(o["name"], o["archiv"]) for o in houses()] == [("Rosenweg 3", "id-linde"), (LINDE, "id-markt")]


def test_property_is_deleted_from_the_list_only(server, houses, house_archive, tasks):
    status, body = send(server, "/api/immobilien/loeschen", seen=SEEN | {"documents": 9})
    assert (status, body) == (200, {"own": ["Musterweg 1"], "properties": []})
    assert houses() == [] and tasks == [("uebernehmen", "")]
    assert send(server, "/api/immobilien/loeschen", seen=SEEN)[0] == 409


def test_own_address_is_saved_and_applied(server, houses, house_archive, tasks):
    def own(*addresses, seen=("Musterweg 1",)):
        return send(server, "/api/eigene-adresse", seen=seen, own=addresses)

    status, body = own("Musterweg 1", "lindenstr. 12")
    assert status == 422 and body["fields"].keys() == {"own"}
    status, body = own("Musterweg 2", seen=())
    assert status == 409 and body["own"] == ["Musterweg 1"] and tasks == []
    status, body = own(" Musterweg 2 ", "Musterweg 2", "")
    assert status == 200 and body["own"] == ["Musterweg 2"] and body["properties"] == [SEEN | {"documents": 9}]
    assert properties.read(properties.file())["eigene_adressen"] == ["Musterweg 2"]
    assert tasks == [("uebernehmen", "")]
    assert own(seen=["Musterweg 2"])[1]["own"] == []


def test_refused_suggestion_is_remembered_and_frees_its_documents(server, houses, house_archive, tasks):
    before = houses()
    for wrong in ("", "   ", None, 7, ["Talstraße 9"]):
        assert send(server, "/api/vorschlaege/ablehnen", address=wrong)[0] == 400, wrong
    for _ in range(2):
        assert send(server, "/api/vorschlaege/ablehnen", address=" Talstraße 9 ")[0] == 200
    assert properties.read(properties.file())["nicht_meine"] == ["Talstraße 9"]
    assert houses() == before and tasks == [("uebernehmen", "")], "the second one waits for the first"


def test_mailbox_password_goes_to_the_archive_only(server, monkeypatch, capfd):
    password, calls = "abcd efgh geheim", []

    class Box:
        def all(self, path):
            return [{"name": "belege@beispiel.example", "imap_server": "imap.gmail.com", "imap_port": 993,
                     "username": "belege@beispiel.example", "password": "**********"}]  # fmt: skip

        def by_name(self, path):
            return {}

        def post(self, path, data):
            calls.append((path, data))
            if broken:
                raise broken.pop()
            return {"id": 4} | data

        def patch(self, path, data):
            return self.post(path, data)

    broken = []
    monkeypatch.setattr(startpage.provision, "admin", lambda *_, **__: Box())
    monkeypatch.setattr(startpage.mail, "keeps_labels", lambda login: True)
    monkeypatch.setattr(startpage.mail, "_write_rules", lambda *_: None)
    listed = json.loads(ask(server, "GET", "/api/postfaecher").body)
    assert listed["accounts"][0]["provider"] == "Gmail" and "password" not in str(listed["accounts"])
    assert [p["own_server"] for p in listed["providers"]] == [False, False, False, True]

    box = {"provider": "Gmail", "address": "belege@beispiel.example", "password": password}
    answers = [send(server, "/api/postfaecher", **box)]
    assert answers[0][0] == 200 and "angeschlossen" in answers[0][1]["message"]
    assert calls[0][1]["password"] == "abcdefghgeheim" and calls[0][1]["imap_server"] == "imap.gmail.com"
    for error in (
        PaperlessError(400, "POST", "mail_accounts/test/"),
        PaperlessError(502, "POST", "x"),
        ValueError("x"),
    ):
        broken.append(error)
        calls.clear()
        answers.append(send(server, "/api/postfaecher", **box))
        assert len(calls) == 1, "a login that does not work is not stored"
    assert [status for status, _ in answers[1:]] == [422, 500, 500]
    own = {"provider": "Eigene Domain oder anderer Anbieter", "address": "a@b.example", "password": password}
    assert send(server, "/api/postfaecher", **own)[1]["fields"].keys() == {"host"}
    assert send(server, "/api/postfaecher", **own, host="imap.b.example", port="viel")[1]["fields"].keys() == {"port"}
    assert send(server, "/api/postfaecher", **(box | {"password": ""}))[1]["fields"].keys() == {"password"}
    noted = ask(server, "GET", "/api/fehler").body.decode()
    assert "geheim" not in str(answers) + noted + "".join(capfd.readouterr())


def test_mailbox_is_disconnected_with_one_login(server, monkeypatch):
    boxes = {name: {"id": id, "name": name, "imap_server": "imap.gmail.com", "imap_port": 993, "username": name}
             for id, name in enumerate(("belege@beispiel.example", "privat@beispiel.example"), 3)}  # fmt: skip
    logins = []

    class Archive:
        def all(self, path):
            return list(boxes.values())

        def by_name(self, path):
            return dict(boxes)

        def delete(self, path):
            assert path == "mail_accounts/3/"
            del boxes["belege@beispiel.example"]

    monkeypatch.setattr(startpage.provision, "admin", lambda *_, **__: logins.append(1) or Archive())
    for bad in ({}, {"address": ""}, {"address": ["belege@beispiel.example"]}):
        assert send(server, "/api/postfaecher/trennen", **bad)[0] == 400
    status, body = send(server, "/api/postfaecher/trennen", address="belege@beispiel.example")
    assert status == 200 and "getrennt" in body["message"] and len(logins) == 1
    assert [a["address"] for a in body["accounts"]] == ["privat@beispiel.example"]
    status, body = send(server, "/api/postfaecher/trennen", address="belege@beispiel.example")
    assert status == 409 and [a["address"] for a in body["accounts"]] == ["privat@beispiel.example"]
    assert server.page.error_count == 0


def test_only_listed_places_are_opened(server, install, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(startpage.os, "startfile", opened.append)

    def call(**data):
        answer = ask(server, "POST", "/api/oeffnen", json.dumps(data))
        return answer.status, json.loads(answer.body).get("error", "")

    for bad in ("C:\\Windows", "../x", "", None, ["eingang"], "EINGANG"):
        assert call(what=bad)[0] == 400
    assert call(what="bericht", year=2025) == (404, "Für 2025 gibt es noch keinen geprüften Beleg.")
    assert call(what="bericht", year="../../x")[0] == 404
    (tmp_path / "berichte" / "Steuer-2025.xlsx").touch()
    assert opened == []
    monkeypatch.setattr(startpage, "allow_in_front", lambda: opened.append("in front"))
    for place in ({"what": "eingang"}, {"what": "bericht", "year": 2025}, {"what": "start"}):
        assert call(**place)[0] == 200
    assert opened[::2] == ["in front"] * 3, "otherwise Windows opens it behind the page"
    assert opened[1::2] == [tmp_path / "eingang", tmp_path / "berichte" / "Steuer-2025.xlsx", ROOT / "start.cmd"]


def test_in_the_desktop_program_nothing_leads_to_start_cmd(server, install, monkeypatch):
    opened = []
    monkeypatch.setattr(startpage.os, "startfile", lambda path, arguments="": opened.append((str(path), arguments)))
    text = 'Bitte "start.cmd" ausführen.'
    assert startpage.wording(text) == text, "without the program start.cmd is right"
    monkeypatch.setenv("STEUER_PROGRAMM", r"C:\Beispiel\Beispiel.exe")
    assert ask(server, "POST", "/api/oeffnen", json.dumps({"what": "start"})).status == 200
    assert opened == [(r"C:\Beispiel\Beispiel.exe", "--neu")]
    click = "Bitte unter „Verwaltung“ auf „Neu starten“ klicken."
    assert json.loads(startpage.wording(json.dumps({"x": text}, ensure_ascii=False))) == {"x": click}
    assert startpage.wording("Bitte start.cmd noch einmal ausführen.") == click
    assert startpage.wording("Das erledigt start.cmd.") == "Das erledigt „Neu starten“ unter „Verwaltung“."


def test_archive_that_does_not_answer_is_no_error_of_the_page(server, install):
    assert ask(server, "GET", "/api/zahlen").status == 503  # no token yet
    settings.save({"WORKER_TOKEN": "t", "PORT_ARCHIV": str(free_port())})
    answer = ask(server, "GET", "/api/zahlen")
    assert answer.status == 503 and json.loads(answer.body)["archive"] is False
    assert server.page.error_count == 0


# start, find and end -----------------------------------------------------------


def test_own_page_is_recognised_and_a_foreign_one_never_gets_the_key(install, server, monkeypatch):
    assert startpage.running(install)
    other_key = settings.Settings(install.values | {"START_KEY": "ein-anderer"})
    assert not startpage.running(other_key)

    seen = []

    class Foreign(startpage.Handler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            self._send(200, ("text/plain", b"0" * 64))

    foreign = startpage.ThreadingHTTPServer(("127.0.0.1", 0), Foreign)
    threading.Thread(target=foreign.serve_forever, args=[0.02], daemon=True).start()
    here = settings.Settings(install.values | {"PORT_START": str(foreign.server_address[1])})
    opened = []
    monkeypatch.setattr(startpage.webbrowser, "open", opened.append)
    monkeypatch.setattr(startpage.subprocess, "Popen", lambda *a, **k: type("Ended", (), {"poll": lambda s: TAKEN})())
    assert not startpage.running(here)
    assert startpage.stop(here), "nothing of ours to end"
    with pytest.raises(RuntimeError, match="anderen Programm"):
        startpage.open_page(here)
    foreign.shutdown()
    foreign.server_close()
    assert seen and opened == []
    assert KEY not in str(seen)


def test_page_opens_only_with_its_full_address(install, server, monkeypatch):
    opened = []
    monkeypatch.setattr(startpage.webbrowser, "open", opened.append)
    startpage.open_page(install)
    assert opened == [f"http://127.0.0.1:{install['PORT_START']}/#schluessel={KEY}"]


SERVER = """
import sys, socketserver
from steuer import settings, startpage
startpage.Server.allow_reuse_address = {reuse}
sys.exit(startpage.serve(settings.load()))
"""


@pytest.fixture
def process():
    """Start the server as a process of its own and end it afterwards."""
    started = []

    def _start(reuse=False):
        started.append(subprocess.Popen([sys.executable, "-c", SERVER.format(reuse=reuse)], cwd=ROOT))
        return started[-1]

    yield _start
    for child in started:
        if child.poll() is None:
            child.kill()
        child.wait(10)


def test_a_second_server_on_the_same_port_ends(install, process):
    first = process()
    wait_for(lambda: startpage.running(install))
    assert process().wait(20) == TAKEN
    assert first.poll() is None and startpage.running(install)


def test_with_the_usual_options_both_would_run(install, process):
    """The reason for allow_reuse_address = False."""
    process(reuse=True)
    wait_for(lambda: startpage.running(install))
    second = process(reuse=True)
    time.sleep(2)
    assert second.poll() is None


def test_start_renew_and_stop_with_a_real_process(install):
    startpage.start(install)
    try:
        started = startpage.errors(install)["since"]
        startpage.start(install)  # changes nothing
        assert startpage.errors(install)["since"] == started
        startpage.renew(install)
        assert startpage.errors(install)["since"] != started
    finally:
        assert startpage.stop(install)
    assert not startpage.running(install)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", int(install["PORT_START"])))


def test_server_ends_when_the_settings_point_elsewhere(install, process):
    """After a change of the port nobody could end the old one. A removed test installation leaves nothing behind."""
    child = process()
    wait_for(lambda: startpage.running(install))
    os.remove(settings.env_path())
    assert child.wait(20) == 0


@pytest.mark.parametrize(("code", "text"), [(TAKEN, "anderen Programm"), (startpage.BLOCKED, "Windows"), (1, "nicht")])
def test_reason_of_a_failed_start_is_told(install, monkeypatch, code, text):
    monkeypatch.setattr(startpage.subprocess, "Popen", lambda *a, **k: type("Ended", (), {"poll": lambda s: code})())
    with pytest.raises(RuntimeError, match=text):
        startpage.start(install)


def test_commands_load_without_the_parts_of_windows():
    """The container imports every module too. There is no winreg, no os.startfile and no CREATE_NO_WINDOW."""
    code = (
        "import os, subprocess, sys, tempfile\n"
        "import httpx, openpyxl\n"  # the standard library of Windows needs these parts itself
        "del os.startfile, subprocess.CREATE_NO_WINDOW\n"
        "sys.modules.update(dict.fromkeys(['winreg', '_winapi', 'msvcrt']))\n"
        "from steuer import cli\n"
        "sys.exit(cli.main(['startseite', '--help']))"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, encoding="utf-8")
    assert done.returncode == 0 and "--open" in done.stdout, done.stderr


@pytest.mark.skipif(not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_update_ends_the_page_before_the_environment_changes():
    script = (ROOT / "scripts" / "bootstrap.ps1").read_bytes()
    assert script.startswith(b"\xef\xbb\xbf"), "Windows PowerShell reads umlauts only with this mark"
    text = script.decode("utf-8-sig")
    assert text.index("Wait-Until { Test-Ollama }") < text.index("startseite --stop") < text.index("uv run steuer up")


# shortcuts ---------------------------------------------------------------------


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A desktop and a Startup folder of a made-up PC, and a program folder with everything Windows allows."""
    desktop, startup = tmp_path / "Schreibtisch für Höfe", tmp_path / "Autostart"
    program = tmp_path / "Stößel & Söhne $(x) %PATH%" / "src" / "steuer" / "startpage.py"
    for folder in (desktop, startup):
        folder.mkdir()
    monkeypatch.setattr(startpage, "__file__", str(program))
    monkeypatch.setattr(startpage, "_shell_folders", lambda: (desktop, startup))
    return desktop, startup


def properties_of(shortcut):
    """What Windows reads from it."""
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $l = (New-Object -ComObject WScript.Shell)"
        ".CreateShortcut($env:LNK); $l.TargetPath, $l.Arguments, $l.IconLocation"
    )
    command = [startpage.POWERSHELL, "-NoProfile", "-Command", script]
    done = subprocess.run(command, capture_output=True, encoding="utf-8", env=os.environ | {"LNK": str(shortcut)})
    return done.stdout.splitlines()


def test_shortcuts_start_the_program_without_a_window(folders, monkeypatch):
    desktop, startup = folders
    settings.save({"AUTOSTART": "ja", "APP_NAME": "Müller: Steuer"})
    s = settings.load()
    monkeypatch.delenv("STEUER_ENV")
    startpage.shortcuts(s)
    program = Path(startpage.__file__).with_name("starter.py")
    for folder, more in ((desktop, " --open"), (startup, "")):
        (shortcut,) = folder.iterdir()
        assert shortcut.name == "Müller  Steuer.lnk"
        target, arguments, icon = properties_of(shortcut)
        assert Path(target) == Path(sys.base_prefix, "pythonw.exe") and Path(target).is_file()
        assert arguments == f'-I "{program}"{more}'
        assert icon == f"{s.data_dir / 'startseite.ico'},0"
    sizes = Image.open(s.data_dir / "startseite.ico").info["sizes"]
    assert sizes == {(n, n) for n in (16, 32, 48, 64, 256)}


def test_only_own_shortcuts_are_replaced_and_removed(folders, tmp_path, capsys):
    (desktop, startup), data = folders, tmp_path / "data"
    s = Settings({"DATA_DIR": str(data), "APP_NAME": "Steuer", "APP_LOGO": str(data / "kaputt.png")})
    (data / "kaputt.png").write_bytes(b"no picture")  # the neutral one is taken
    for name in ("Steuer.lnk", "Anderes.lnk"):
        (desktop / name).write_bytes(b"of somebody else")
    startpage._write_shortcuts(s, desktop, startup, True)
    assert (desktop / "Steuer.lnk").read_bytes() == b"of somebody else" and "heißt schon" in capsys.readouterr().out
    startpage._write_shortcuts(Settings(s.values | {"APP_NAME": "Belege"}), desktop, startup, True)
    assert {p.name for p in desktop.iterdir()} == {"Steuer.lnk", "Anderes.lnk", "Belege.lnk"}
    assert {p.name for p in startup.iterdir()} == {"Belege.lnk"}, "the earlier name is gone"
    startpage._write_shortcuts(s, desktop, startup, False)
    assert {p.name for p in desktop.iterdir()} == {"Steuer.lnk", "Anderes.lnk"} and not list(startup.iterdir())


@pytest.mark.parametrize("answer", ["ja", "nein", ""])
def test_test_installation_and_open_question_leave_no_shortcuts(answer, monkeypatch):
    monkeypatch.setattr(startpage, "_write_shortcuts", lambda *_: pytest.fail("written"))
    monkeypatch.setattr(startpage, "_shell_folders", lambda: pytest.fail("looked for"))
    startpage.shortcuts(Settings({"AUTOSTART": answer}))
    if not answer:
        monkeypatch.delenv("STEUER_ENV")
        startpage.shortcuts(Settings({"AUTOSTART": answer}))


def test_windows_names_the_real_folders():
    assert all(folder.is_absolute() for folder in startpage._shell_folders())


def test_starter_uses_only_the_standard_library_and_speaks_up(monkeypatch, tmp_path):
    code = f"import runpy; runpy.run_path({str(Path(starter.__file__))!r})"
    assert subprocess.run([sys.executable, "-I", "-S", "-c", code]).returncode == 0
    shown = []
    monkeypatch.setattr(starter, "show", shown.append)
    monkeypatch.setattr(starter, "ROOT", tmp_path)  # without .venv
    assert starter.main(["--open"]) == 1 and shown == [starter.HELP]
    answer = subprocess.CompletedProcess([], 1, "Port 8020 wird schon benutzt.\n")
    monkeypatch.setattr(starter.subprocess, "run", lambda *_, **__: answer)
    assert starter.main([]) == 1 and len(shown) == 1, "nobody has asked for the page after signing in"
    assert starter.main(["--open"]) == 1 and shown[1] == "Port 8020 wird schon benutzt."
    answer.stdout = "Traceback (most recent call last): secret"
    assert starter.main(["--open"]) == 1 and shown[2] == starter.HELP
