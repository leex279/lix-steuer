"""The tasks of the start page, with small made-up programs instead of the real commands."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from steuer import cli, jobs, settings, up
from steuer.jobs import APPLY, Busy, Job, Jobs

UMLAUTS = "import time; print('Übernähme läuft', flush=True); time.sleep(1.5); print('fertig für Höfe')"
WAIT = "import time; time.sleep(60)"


def made_up(**programs) -> Jobs:
    """Every step is a line of Python."""
    steps = {name: [(code,)] if isinstance(code, str) else code for name, code in programs.items()}
    return Jobs((sys.executable, "-X", "utf8", "-c"), steps)


def wait_for(check, seconds=20):
    end = time.monotonic() + seconds
    while not (result := check()):
        assert time.monotonic() < end, "took too long"
        time.sleep(0.02)
    return result


def finished(running: Jobs, name: str) -> dict:
    wait_for(lambda: not running.state()["current"])
    return running.state()["jobs"][name]


def test_output_arrives_while_the_task_runs():
    running = made_up(sichern=UMLAUTS)
    running.start("sichern")
    wait_for(lambda: running.state()["jobs"]["sichern"]["lines"] == ["Übernähme läuft"])
    assert running.state()["current"] == "sichern"
    done = finished(running, "sichern")
    assert done["lines"] == ["Übernähme läuft", "fertig für Höfe"]
    assert (done["running"], done["ok"], done["stopped"]) == (False, True, False)


def test_carriage_return_replaces_the_line():
    job = Job("import", "")
    for piece in ("Gefunden: 2\r", "\n", "\r1 von 2 Dateien", "\r", "2 von 2 Dateien", "\nFertig\r\n"):
        job.write(piece)
    assert job.state()["lines"] == ["Gefunden: 2", "2 von 2 Dateien", "Fertig"]
    job.write("\n".join(map(str, range(3000))))
    assert len(job.state()["lines"]) <= jobs.MAX_LINES + 1 and job.state()["lines"][-1] == "2999"


def test_failures_and_a_second_task():
    running = made_up(sichern="import sys; print('Das Laufwerk fehlt'); sys.exit(3)", nochmal=WAIT.replace("60", "1"))
    running.start("nochmal")
    with pytest.raises(Busy) as e:
        running.start("sichern")
    assert e.value.name == "nochmal"
    assert finished(running, "nochmal")["ok"]
    running.start("sichern")
    done = finished(running, "sichern")
    assert not done["ok"] and done["lines"] == ["Das Laufwerk fehlt"]


def test_second_step_runs_only_after_the_first_worked():
    running = made_up(sichern=[("raise SystemExit(1)",), ("print('zweiter')",)])
    running.start("sichern")
    done = finished(running, "sichern")
    assert not done["ok"] and done["lines"] == []


def test_a_changed_list_reaches_the_reader_although_a_document_could_not_be_checked():
    running = made_up(**{APPLY: [("raise SystemExit(1)",), ("print('zweiter')",)]})
    running.start(APPLY)
    done = finished(running, APPLY)
    assert not done["ok"] and done["lines"] == ["zweiter"]
    assert done["failed"] and done["step"] == 2, "the page must not say that everything before has worked"


def test_state_says_which_step_runs():
    """After the second one the documents are ready, and the page can say so."""
    running = made_up(**{APPLY: [("pass",), (WAIT.replace("60", "1"),), ("pass",)]})
    running.start(APPLY)
    wait_for(lambda: running.state()["jobs"][APPLY]["step"] == 2)
    assert running.state()["jobs"][APPLY]["running"]
    assert finished(running, APPLY)["step"] == 3


def test_folder_is_one_argument_and_no_shell():
    seen = "import sys; print(sys.argv[1:])"
    running = made_up(vorschau=[(seen, jobs.FOLDER, "--go")])
    running.start("vorschau", "D:\\Alte Belege & mehr %PATH%")
    assert finished(running, "vorschau")["lines"] == [str(["D:\\Alte Belege & mehr %PATH%", "--go"])]
    running.start("vorschau")
    assert finished(running, "vorschau")["lines"] == ["['--go']"]


@pytest.mark.skipif(os.name != "nt", reason="uses taskkill")
def test_only_the_import_can_be_stopped_and_takes_its_children_along():
    child = f"import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', {WAIT!r}]).pid, flush=True); {WAIT}"
    running = made_up(**{"import": child, "sichern": WAIT.replace("60", "0.5")})
    running.start("sichern")
    assert not running.stop()
    finished(running, "sichern")
    assert not running.stop()
    running.start("import")
    pid = int(wait_for(lambda: running.state()["jobs"]["import"]["lines"])[0])
    assert running.stop()
    done = finished(running, "import")
    assert done["stopped"] and not done["ok"]
    listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    assert str(pid) not in listed


def test_several_changes_during_a_task_are_applied_once_afterwards():
    running = made_up(**{"sichern": WAIT.replace("60", "0.5"), APPLY: "print('neu')"})
    starts, start = [], running.start
    running.start = lambda name, folder="": starts.append(name) or start(name, folder)
    running.start("sichern")
    running.apply()
    running.apply()
    assert running.state()["waiting"]
    wait_for(lambda: APPLY in running.state()["jobs"] and not running.state()["current"])
    assert starts == ["sichern", APPLY] and not running.state()["waiting"]
    running.apply()
    assert finished(running, APPLY)["ok"] and starts == ["sichern", APPLY, APPLY]


def test_decisions_wait_only_while_documents_are_checked():
    running = made_up(**{APPLY: [("pass",), ("pruefen",)]})
    running._step = ("pruefen", "--nochmal")
    assert not running.judging()
    running.current = Job(APPLY, "")
    assert running.judging()
    running._step = ("up", "--apply")
    assert not running.judging()


def test_every_task_is_a_command_of_the_program(tmp_path, monkeypatch, capsys):
    """Spelling mistakes would show only when somebody clicks."""
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    for steps in jobs.STEPS.values():
        for step in steps:
            with pytest.raises(SystemExit) as e:
                cli.main([*(p for p in step if p != jobs.FOLDER), "--help"])
            assert e.value.code == 0, step
    capsys.readouterr()


def test_applying_does_not_judge_the_installation(tmp_path, monkeypatch, capsys):
    """An old backup makes `up` end with 1. That must not look as if the property was not taken over."""
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    (tmp_path / "data").mkdir()
    settings.save({"DATA_DIR": str(tmp_path / "data")})
    done = []
    monkeypatch.setattr(up, "apply", lambda s: done.append(s) or s)
    monkeypatch.setattr(up.doctor, "run", lambda s: pytest.fail("no checks"))
    monkeypatch.setattr(up.startpage, "renew", lambda s: pytest.fail("the page stays"))
    monkeypatch.setattr(up.startpage, "open_page", lambda s: pytest.fail("no browser"))
    assert cli.main(["up", "--apply"]) == 1 and "noch nicht fertig" in capsys.readouterr().out
    (tmp_path / "data" / "leser.env").touch()
    assert cli.main(["up", "--apply"]) == 0 and len(done) == 1
