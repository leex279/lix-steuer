"""The answers for the desktop program. Docker, winget and the real PC are never touched."""

import contextlib
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from steuer import doctor, hardware, program, settings, startpage, up, wizard
from steuer.settings import ROOT, Settings

THERE = [{"name": name, "there": True} for name in ("WSL", "Docker Desktop", "Ollama", "uv", "VM-Plattform")]


@pytest.fixture(autouse=True)
def pc(tmp_path, monkeypatch):
    """A made-up PC: 16 GB card, own Documents folder, one drive, nothing installed yet that could be started."""
    settings.save({"DATA_DIR": str(tmp_path / "data")}, tmp_path / ".env")
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    for variable in ("STEUER_PROGRAMM", "STEUER_LOGO"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(wizard, "_personal_folders", lambda: [tmp_path / "Dokumente", tmp_path / "Desktop"])
    monkeypatch.setattr(hardware, "memory_gib", lambda s: float(s.get("VRAM_GB") or 15.9))
    monkeypatch.setattr(os, "listdrives", lambda: [tmp_path.drive + "\\"])
    (tmp_path / "Dokumente").mkdir()
    (tmp_path / "data").mkdir()


@pytest.fixture
def script(monkeypatch):
    """What scripts/bootstrap.ps1 answers."""
    answer = SimpleNamespace(code=0, text="", calls=[], programs=THERE)

    def run(*switches):
        answer.calls.append(switches[0])
        listing = switches[0] == "-Missing"
        return SimpleNamespace(
            returncode=0 if listing else answer.code, stdout=json.dumps(answer.programs) if listing else answer.text
        )

    monkeypatch.setattr(program, "_bootstrap", run)
    return answer


@pytest.fixture
def setup(script, monkeypatch, tmp_path):
    """`up` without Docker. It notes what it was called with and leaves what a finished setup leaves."""
    seen = SimpleNamespace(result=0, before={}, error=None)

    def fake(interactive, step, count, agree):
        seen.before = settings.load().values
        assert not interactive and agree("Stattdessen 8011 nehmen?")
        step("Sprachmodelle")
        count("qwen3.5:9b", 1, 4)
        if seen.error:
            raise seen.error
        (tmp_path / "data" / "leser.env").touch()
        return seen.result

    monkeypatch.setattr(up, "up", fake)
    return seen


def told(command, **choices):
    events = []
    command(choices, lambda **values: events.append(values))
    return events


def show(**choices):
    return program.state(settings.load(), choices)


# suggestions -------------------------------------------------------------------


def test_an_empty_pc_gets_suggestions_without_a_problem(script, tmp_path):
    before = sorted(tmp_path.rglob("*"))
    page = show()
    assert page["state"] == "new" and page["problems"] == []
    assert page["base"] == str(tmp_path / "Dokumente" / "Steuer-Assistent")
    assert [folder["path"] for folder in page["folders"]] == [
        os.path.join(page["base"], folder) for folder in ("Archiv", "Eingang", "Excel-Übersichten")
    ]
    assert page["memory"] == 16 and page["steuerllm"] and not page["licensed"], "nobody is asked to agree by default"
    assert "uv" not in [p["name"] for p in page["programs"]] and len(page["programs"]) == 4, "uv runs this command"
    assert sorted(tmp_path.rglob("*")) == before and len(settings.load().values) == 1, "looking changes nothing"


def test_a_folder_with_files_of_somebody_else_is_not_suggested(script, tmp_path):
    foreign = tmp_path / "Dokumente" / "Steuer-Assistent" / "Archiv"
    foreign.mkdir(parents=True)
    (foreign / "Vertrag.pdf").touch()
    assert show()["base"] == str(tmp_path / "Dokumente" / "Steuer-Assistent 2")


def test_the_backup_goes_to_another_drive_inside_the_pc(script, monkeypatch, tmp_path):
    import ctypes

    kinds = {"C:\\": 3, "E:\\": 2, "F:\\": 3, "G:\\": 3, "Z:\\": 4}  # 2 is a stick, 4 the network
    free = {"F:\\": 10, "G:\\": 900}
    monkeypatch.setattr(os, "listdrives", lambda: list(kinds))
    monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda drive: kinds[drive])
    monkeypatch.setattr(program.Path, "exists", lambda path: str(path) in kinds or os.path.exists(path))
    monkeypatch.setattr(program.shutil, "disk_usage", lambda path: SimpleNamespace(free=free.get(str(path), 0)))
    assert str(program._backup(program.Path("C:\\Dokumente\\Steuer-Assistent"))) == "G:\\Steuer-Assistent-Sicherung"


def test_choices_are_checked_with_the_same_rules_as_in_the_console(script, tmp_path):
    full = tmp_path / "Ablage" / "Eingang"
    full.mkdir(parents=True)
    (full / "Rechnung.pdf").touch()
    page = show(base=str(tmp_path / "Ablage"), backup=str(tmp_path / "Sicherung"))
    chosen = Settings(settings.load().values | program.wanted(settings.load(), {"base": str(tmp_path / "Ablage")}))
    assert len(page["problems"]) == 1 and "enthält schon Dateien" in page["problems"][0]
    assert page["problems"][0] in wizard.check_dirs(chosen)
    assert any("demselben Laufwerk" in hint for hint in page["hints"])
    assert "ganzen Pfad" in show(base="Ablage")["problems"][0]


def test_a_small_card_never_gets_the_large_tax_model(script):
    page = show(memory=8, steuerllm=True)
    assert page["model"] == "qwen3.5:4b" and not page["steuerllm"] and not page["licensed"] and page["notice"]


# setup -------------------------------------------------------------------------


def test_setup_saves_the_choices_first_and_reports_every_step(setup, tmp_path):
    events = told(program.set_up, base=str(tmp_path / "Haus"), steuerllm=True)
    assert setup.before["ARCHIVE_DIR"] == str(tmp_path / "Haus" / "Archiv")
    assert setup.before["TAX_MODEL"] == hardware.STEUERLLM and setup.before["AUTOSTART"] == "nein"
    assert events == [
        {"step": "Programme", "note": ""},
        {"step": "Sprachmodelle"},
        {"model": "qwen3.5:9b", "done": 1, "total": 4},
        {"end": "done", "open": []},
    ]
    assert program.progress(settings.load()) == "ready"
    assert told(program._show) == [{"name": "Steuer-Assistent", "state": "ready", "steps": program.STEPS}]
    assert wizard.open_questions(settings.load()) is False, "start.cmd has nothing left to ask"


def test_no_tick_means_no_licence_and_is_not_asked_again(setup):
    told(program.set_up, steuerllm=False)
    assert settings.load()["TAX_MODEL"] == settings.load()["READ_MODEL"] == "qwen3.5:9b"


@pytest.mark.parametrize("missing", ["VM-Plattform", "Docker Desktop"])
def test_the_person_learns_about_the_question_of_windows_before_it_comes(setup, script, missing):
    script.programs = [program | {"there": program["name"] != missing} for program in THERE]
    note = told(program.set_up)[0]["note"]
    assert "Bitte mit „Ja“ bestätigen." in note and program.TERMS in note


def test_after_a_restart_it_goes_on_with_the_same_answers(setup, script, tmp_path):
    script.code = program.NEEDS_REBOOT
    assert told(program.set_up, base=str(tmp_path / "Haus"), steuerllm=True)[-1] == {"end": "reboot"}
    saved = settings.load().values
    assert program.progress(settings.load()) == "started" and show()["base"] == str(tmp_path / "Haus")
    script.code = 0
    assert told(program.set_up)[-1]["end"] == "done"
    assert settings.load().values == saved


def test_the_folder_can_still_be_changed_after_a_failed_start(setup, tmp_path):
    setup.error = RuntimeError("Docker konnte nicht alles starten")
    with pytest.raises(RuntimeError):
        told(program.set_up, base=str(tmp_path / "Haus"))
    setup.error = None
    told(program.set_up, base=str(tmp_path / "Anders"))
    assert settings.load()["INBOX_DIR"] == str(tmp_path / "Anders" / "Eingang")


def test_documents_fix_the_folders(script, tmp_path):
    told_values = {key: str(tmp_path / "Haus" / name) for key, name in wizard.SUGGESTED.items()}
    settings.save(told_values)
    wizard.prepare_dirs(settings.load())
    (tmp_path / "Haus/Archiv/documents/originals").mkdir(parents=True)
    (tmp_path / "Haus/Archiv/documents/originals/1.pdf").touch()
    assert show(base=str(tmp_path / "Neu"))["base"] == str(tmp_path / "Haus")


def test_bad_folders_stop_before_anything_is_saved_or_installed(setup, script, tmp_path):
    with pytest.raises(RuntimeError, match="Hauptordner von Windows"):
        told(program.set_up, backup=str(tmp_path / "Dokumente"))
    assert script.calls == [] and len(settings.load().values) == 1


def test_only_the_last_sentences_of_the_script_reach_the_person(setup, script):
    script.code, script.text = (
        1,
        "Diese Programme fehlen:\r\n  - Ollama\r\n\r\nDas hat nicht geklappt: Ollama.\r\nBitte von Hand.\r\n",
    )
    with pytest.raises(RuntimeError, match="^Das hat nicht geklappt: Ollama. Bitte von Hand.$"):
        told(program.set_up)


def test_open_points_of_the_check_are_shown_at_the_end(setup, monkeypatch):
    setup.result = 1
    lines = [doctor.Line(True, "gut", "a"), doctor.Line(False, "Die letzte Sicherung ist alt.", "b")]
    monkeypatch.setattr(doctor, "lines", lambda s: iter(lines))
    assert told(program.set_up)[-1] == {"end": "done", "open": ["Die letzte Sicherung ist alt."]}


def test_a_new_version_is_set_up_again(setup, monkeypatch):
    told(program.set_up)
    monkeypatch.setattr(program, "version", lambda package: "9.9.9")
    assert program.progress(settings.load()) == "outdated"


def test_name_and_logo_of_a_release_are_taken_over_once(setup, monkeypatch, tmp_path):
    logo = tmp_path / "logo.png"
    logo.touch()
    monkeypatch.setenv("STEUER_PROGRAMM", r"C:\Programme\Beispiel\Beispiel.exe")
    monkeypatch.setenv("STEUER_LOGO", str(logo))
    told(program.set_up)
    assert settings.load()["APP_NAME"] == "Beispiel" and settings.load()["APP_LOGO"] == str(logo)
    settings.save({"APP_NAME": "Eigener Name"})
    told(program.set_up)
    assert settings.load()["APP_NAME"] == "Eigener Name"


@pytest.mark.parametrize(("stored", "after"), [("", "Beispiel Steuer"), ("Beispiel", "Beispiel Steuer"), ("X", "X")])
def test_the_title_of_a_release_replaces_only_the_name_of_its_file(setup, monkeypatch, tmp_path, stored, after):
    monkeypatch.setenv("STEUER_PROGRAMM", r"C:\Programme\Beispiel\Beispiel.exe")
    monkeypatch.setattr(settings, "BRAND", tmp_path / "marke.json")
    settings.BRAND.write_text('{"title": "Beispiel Steuer"}', "utf-8")
    settings.save({"APP_NAME": stored})
    assert program.state(settings.load(), {})["name"] == after
    told(program.set_up)
    assert settings.load()["APP_NAME"] == after
    assert settings.load().dir("ARCHIVE_DIR").parent.name == "Beispiel"


# every day ---------------------------------------------------------------------


@pytest.mark.parametrize("state, repaired", [("running", False), ("exited", True), ("", True)])
def test_the_page_comes_first_and_then_what_does_not_run(script, monkeypatch, state, repaired):
    order = []
    settings.save({"START_KEY": "geheim"})
    monkeypatch.setattr(startpage, "start", lambda s: order.append("page"))
    monkeypatch.setattr(doctor, "expected_services", lambda: ["db"])
    rows = [{"Service": "db", "State": state, "Health": ""}] if state else []
    monkeypatch.setattr(doctor, "containers", lambda: rows)
    monkeypatch.setattr(up, "apply", lambda s: order.append("apply"))
    events = told(program.open_page)
    assert events == [{"address": "http://127.0.0.1:8020/#schluessel=geheim"}]
    assert order == (["page", "apply"] if repaired else ["page"]) and script.calls == ["-Install"]


@pytest.mark.parametrize("docker", [True, False])
def test_removing_the_program_stops_everything_and_deletes_nothing(setup, monkeypatch, docker):
    told(program.set_up)
    calls = []
    monkeypatch.setattr(startpage, "shortcuts", lambda s: calls.append(f"shortcuts {s['AUTOSTART']}"))
    monkeypatch.setattr(startpage, "stop", lambda s: calls.append("page"))
    monkeypatch.setattr(doctor, "docker_running", lambda: docker)
    monkeypatch.setattr(doctor, "compose", lambda *args: calls.append(" ".join(args)))
    with contextlib.nullcontext() if docker else pytest.raises(RuntimeError, match="Docker Desktop läuft nicht"):
        told(program.end)
    assert calls == ["shortcuts nein", "page", *(["--profile apps down"] if docker else [])]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Bitte start.cmd noch einmal ausführen.", "Bitte Beispiel neu öffnen."),
        ("installieren und start.cmd danach noch einmal öffnen.", "installieren und Beispiel danach neu öffnen."),
        ("Das erledigt start.cmd.", "Das erledigt Beispiel."),
    ],
)
def test_messages_name_the_program_and_not_a_file_nobody_has_seen(text, expected):
    assert program.wording(text, "Beispiel") == expected


def test_stdout_has_nothing_but_json(tmp_path):
    """The real command as the desktop program calls it. A bad choice is enough to see a setup that fails."""
    choices = json.dumps({"base": "Übersicht", "backup": str(tmp_path / "Sicherung")}).encode()
    command = [sys.executable, "-m", "steuer.cli", "programm", "einrichten"]
    done = subprocess.run(command, input=choices, capture_output=True, cwd=ROOT, timeout=60)
    event = json.loads(done.stdout)
    assert done.returncode == 1 and done.stderr == b"" and event["end"] == "failed"
    assert "ganzen Pfad" in event["text"] and "ganzen Pfad" in (tmp_path / "data/programm.log").read_text("utf-8")
