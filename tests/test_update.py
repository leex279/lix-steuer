"""Updates by a click: only what the maker has signed is believed, and only the announced file is started."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from importlib.metadata import version
from pathlib import Path

import httpx
import pytest

from scripts import ankuendigung
from steuer import cli, settings, startpage, update

# A made-up pair of keys, only for these tests.
KEY = int(
    "e2a4c7532799c231fbbbdee111922edec55e2a740fb623eeecc28acbb87502a0a3ccb48b50ca56590975deee99822752231b"
    "59e7d292153f52819374f9957eabddc59ddb42b3b4cde203d93ab371985f28cfffd685098300cfc613f89661c90e6115ea21"
    "48005bed7bdb7dafba00fa77df28f1f64db91898ba01c8453fbe4942d7f77e862ff14c944e04319aa6400a0489903aa09ba4"
    "1d373fa8abe954ffaaceff366a8646274e54a10ca8bfa272ca5dbd3ac4a322cdf4f35c59446237593b45bf00a5a0cc85520e"
    "658fc2813d0c0c4ec1fa9af5a7521ebf535938e87374c492b841b291f0acf3020122febd0196323d7e80279ced7710178f85"
    "79dd30c3d5d7",
    16,
)
OWN = int(
    "65984ab7664580ed09f465cccb2515b88b8d920733b1c87ac60bd0ced051374bce11298f57b853ab96d78d06b4ae48b50382"
    "b3b2fccbba15880508960379356e923b8eeee6000b58cceb3fb9960da22969f08f34d8aef257ef4b51d1798bbce622b4019f"
    "4898cc9c708c6bd3555431f28108e829aa1e823d9807cb7feb3a7fb8cc397ad88acaeed2f9f0be39b8d6d1bae935bfa927b2"
    "4da7858c238839bcd94da19ca95e84b17511b647c0f71e50f9de44eea8f653641b2e3b948f681d5669e8941ba3f031d9446f"
    "bd51e57f7354122ae3dc3b10804cde20b2071df70d0ed41ace2ceff478adaa49ded3759038e96c4be5d8554eac4839799bf3"
    "16090ed91155",
    16,
)

SETUP = b"MZ made-up setup file" * 100
ADDRESS, FILE = "https://beispiel.test/update.txt", "https://beispiel.test/v9.0.0/Setup.exe"
NEWER = {"version": "9.0.0", "setup": FILE, "size": len(SETUP), "sha256": hashlib.sha256(SETUP).hexdigest(),
         "notes": "https://beispiel.test/v9.0.0"}  # fmt: skip


def signed(given: dict | bytes, own: int = OWN) -> bytes:
    data = given if isinstance(given, bytes) else json.dumps(given).encode()
    tail = b"\0" + update.SHA256 + hashlib.sha256(data).digest()
    block = b"\0\1" + b"\xff" * (256 - len(tail) - 2) + tail
    return data + b"\n" + pow(int.from_bytes(block), own, KEY).to_bytes(256).hex().encode() + b"\n"


@pytest.fixture
def maker(tmp_path, monkeypatch):
    """An installed program, and the pages of its maker. `maker[address]` is what lies there."""
    pages = {ADDRESS: signed(NEWER), FILE: SETUP}

    def answer(request: httpx.Request) -> httpx.Response:
        content = pages[str(request.url)]
        if isinstance(content, Exception):
            raise content
        return httpx.Response(200 if content else 404, content=content)

    def stream(method, url, **more):
        client = httpx.Client(transport=httpx.MockTransport(answer), follow_redirects=more["follow_redirects"])
        return client.stream(method, url)

    monkeypatch.setattr(update.httpx, "stream", stream)
    monkeypatch.setattr(settings, "BRAND", tmp_path / "marke.json")
    monkeypatch.setattr(update, "UV", tmp_path / "uv.exe")
    settings.BRAND.write_text(json.dumps({"updates": {"address": ADDRESS, "key": f"{KEY:x}"}}), "utf-8")
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    settings.save({"DATA_DIR": str(tmp_path / "data")})
    started = []
    monkeypatch.setattr(update.os, "startfile", lambda path: started.append(Path(path).read_bytes()), raising=False)
    monkeypatch.setattr(startpage, "allow_in_front", lambda: None)
    pages["started"] = started
    return pages


# what is believed --------------------------------------------------------------


def test_only_the_whole_announcement_of_the_maker_counts():
    text = signed(NEWER)
    assert update.announced(text, KEY) == update.Release(**NEWER)
    data, signature = text.split(b"\n")[:2]
    other = json.dumps(NEWER | {"setup": "https://boese.test/Setup.exe"}).encode()
    for wrong in (
        other + b"\n" + signature,
        data + b"\n" + signature[:-2],
        data + b"\n" + b"00" * 256,
        data + b"\n" + (b"%0512x" % 1),
        data + b"\n" + (b"%0512x" % KEY),
        data + b"\nkeine Unterschrift",
        data + b"\n\xff\xfe",
        data,
        b"",
        b"<html>Seite nicht gefunden</html>",
        signed(NEWER, OWN - 2),
        signed(b"[1]"),
        signed({"version": "9.0.0"}),
        signed(NEWER | {"version": "9.0"}),
        signed(NEWER | {"version": "9.0.0-beta"}),
    ):
        with pytest.raises(RuntimeError, match="nicht echt"):
            update.announced(wrong, KEY)


def test_a_signature_for_another_key_is_refused():
    with pytest.raises(RuntimeError):
        update.announced(signed(NEWER), KEY + 2)


def test_later_announcements_may_say_more():
    assert update.announced(signed(NEWER | {"mindestens": "0.4.0"}), KEY).version == "9.0.0"


@pytest.mark.parametrize(("there", "offered"), [("9.0.0", True), (version("steuer"), False), ("0.0.9", False)])
def test_only_a_newer_version_is_offered(maker, there, offered):
    maker[ADDRESS] = signed(NEWER | {"version": there})
    assert bool(update.look(settings.brand()["updates"])) == offered


def test_versions_are_compared_as_numbers():
    assert update.numbers("0.10.0") > update.numbers("0.9.12")


def test_an_endless_announcement_is_given_up(maker):
    maker[ADDRESS] = b"x" * (update.MAX_ANNOUNCEMENT + 1)
    with pytest.raises(RuntimeError):
        update.look(settings.brand()["updates"])


# the task ----------------------------------------------------------------------


def test_the_announced_file_is_loaded_and_started(maker, tmp_path, capsys):
    old = tmp_path / "data/update/Setup.exe"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"from the last time")
    assert cli.main(["update"]) == 0
    assert maker["started"] == [SETUP]
    said = capsys.readouterr().out
    assert "\r1 von 1 MB" in said or "\r0 von 1 MB" in said
    assert said.endswith("Version 9.0.0 wird installiert.\n")


@pytest.mark.parametrize("wrong", [SETUP[:-1], SETUP + b"x", SETUP[:-1] + b"x"])
def test_any_other_file_is_deleted_and_never_started(maker, tmp_path, capsys, wrong):
    maker[FILE] = wrong
    assert cli.main(["update"]) == 1
    assert "nicht die angekündigte" in capsys.readouterr().err
    assert not maker["started"] and not (tmp_path / "data/update/Setup.exe").exists()


@pytest.mark.parametrize("page", [ADDRESS, FILE])
@pytest.mark.parametrize("what", [httpx.ConnectError("off"), b""], ids=["offline", "missing"])
def test_without_an_answer_nothing_is_started(maker, capsys, page, what):
    maker[page] = what
    assert cli.main(["update"]) == 1
    assert "Verbindung zum Internet" in capsys.readouterr().err and not maker["started"]


@pytest.mark.parametrize("what", ["startfile", "mkdir"])
def test_a_file_that_cannot_be_kept_or_opened_is_told(maker, monkeypatch, capsys, what):
    def refused(*args, **more):
        raise OSError("virus scanner")

    monkeypatch.setattr(update.os if what == "startfile" else update.Path, what, refused)
    assert cli.main(["update"]) == 1
    said = capsys.readouterr()
    assert "Virenschutz" in said.err and "wird installiert" not in said.out and not maker["started"]


def test_a_forged_announcement_starts_nothing(maker, capsys):
    maker[ADDRESS] = signed(NEWER, OWN - 2)
    assert cli.main(["update"]) == 1
    assert "nicht echt" in capsys.readouterr().err and not maker["started"]


def test_nothing_newer_loads_nothing(maker, capsys):
    maker[ADDRESS], maker[FILE] = signed(NEWER | {"version": "0.0.1"}), RuntimeError("was asked")
    assert cli.main(["update"]) == 0
    assert "keine neuere" in capsys.readouterr().out and not maker["started"]


def test_a_copy_without_setup_file_has_no_updates(maker, capsys):
    settings.BRAND.unlink()
    assert cli.main(["update"]) == 1 and not maker["started"]
    assert startpage.update.Updates(None).state() is None


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks a running program")
def test_the_setup_waits_until_the_window_has_started_everything(maker, monkeypatch):
    import subprocess

    shutil.copy(Path(os.environ["SYSTEMROOT"], "System32/PING.EXE"), update.UV)
    running = subprocess.Popen([update.UV, "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL)
    waited = []

    def sleep(seconds):
        waited.append(seconds)
        if len(waited) == 3:
            running.kill()
            running.wait()

    try:
        monkeypatch.setattr(update.time, "sleep", sleep)
        update.wait_for_uv()
        assert len(waited) >= 3
    finally:
        running.kill()
        running.wait()


# what the page knows -----------------------------------------------------------


def look(updates: update.Updates, **how) -> dict:
    import time

    updates.start(**how)
    end = time.monotonic() + 10
    while updates.state()["running"] and time.monotonic() < end:
        time.sleep(0.01)
    return updates.state()


def test_the_page_looks_by_itself_once_a_day(maker, monkeypatch):
    updates = update.Updates(lambda *error: pytest.fail(str(error)))
    state = look(updates)
    assert state["newer"] == {"version": "9.0.0", "notes": NEWER["notes"]} and state["time"] and not state["failed"]
    maker[ADDRESS] = signed(NEWER | {"version": "9.0.1"})
    assert look(updates)["newer"]["version"] == "9.0.0", "not asked again"
    assert look(updates, now=True)["newer"]["version"] == "9.0.1"
    updates.next -= update.DAY
    maker[ADDRESS] = signed(NEWER | {"version": "9.0.2"})
    assert look(updates)["newer"]["version"] == "9.0.2"


@pytest.mark.parametrize(
    ("what", "said"),
    [(httpx.ConnectError("off"), "Verbindung"), (b"", "Verbindung"), (b"<html>", "nicht echt")],
)
def test_a_look_without_result_keeps_what_is_known_and_says_why(maker, what, said):
    updates = update.Updates(lambda *error: pytest.fail(str(error)))
    look(updates)
    maker[ADDRESS] = what
    state = look(updates, now=True)
    assert said in state["failed"] and state["newer"]["version"] == "9.0.0"


# the side of the maker ---------------------------------------------------------


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_what_the_maker_writes_is_what_the_program_believes(tmp_path, monkeypatch, capsys):
    key, setup, out = tmp_path / "key.pem", tmp_path / "Setup.exe", tmp_path / "update.txt"
    setup.write_bytes(SETUP)

    def call(*args):
        monkeypatch.setattr("sys.argv", ["ankuendigung.py", *map(str, args)])
        ankuendigung.main()

    call("--new-key", key)
    public = int(capsys.readouterr().out, 16)
    with pytest.raises(SystemExit, match="already"):
        call("--new-key", key)
    call(
        "--key", key, "--setup", setup, "--version", "9.0.0", "--address", FILE, "--notes", NEWER["notes"], "--out", out
    )
    assert update.announced(out.read_bytes(), public) == update.Release(**NEWER)
