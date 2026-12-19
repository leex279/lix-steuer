"""Every check finds its problem, and nothing secret or private appears on screen."""

import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from steuer import backup, doctor, hardware, model, settings, startpage, wizard
from steuer.settings import SECRET_KEYS, Settings

NOW = datetime(2026, 3, 10, 12, tzinfo=UTC)
SECRETS = {key: f"geheim-{key}" for key in SECRET_KEYS}


@pytest.fixture
def install(tmp_path, monkeypatch):
    """A prepared installation with folders, .env and leser.env."""
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    monkeypatch.setattr(wizard, "_personal_folders", lambda: [tmp_path / "Dokumente"])
    names = {"ARCHIVE_DIR": "archiv", "INBOX_DIR": "eingang", "REPORT_DIR": "berichte", "BACKUP_DIR": "sicherung"}
    values = {key: str(tmp_path / name) for key, name in names.items()} | {"DATA_DIR": str(tmp_path / "data")}
    values |= SECRETS | {"READ_MODEL": "qwen3.5:9b", "TAX_MODEL": hardware.STEUERLLM}
    settings.save(values)
    wizard.prepare_dirs(Settings(values))
    (tmp_path / "data" / "leser.env").touch()
    monkeypatch.setattr(startpage, "running", lambda s: True)
    monkeypatch.setattr(startpage, "errors", lambda s: {"since": NOW.isoformat(), "count": 0, "last": []})
    return Settings(values)


def row(service, state="running", health="healthy", publishers=()):
    """Shape recorded from `docker compose ps -a --format json`, version 5.5.0."""
    ports = [{"URL": url, "TargetPort": 1, "PublishedPort": port, "Protocol": "tcp"} for url, port in publishers]
    return {"Service": service, "State": state, "Health": health, "Publishers": ports, "ExitCode": 0}


def bad(lines):
    return [line.text for line in lines if not line.ok]


def test_services():
    rows = [row("db"), row("tika", health=""), row("chat", health="starting"), row("leser", "exited", "")]
    assert bad(doctor.check_services(["db", "tika"], rows)) == []
    down, weak = bad(doctor.check_services(["chat", "db", "leser", "worker"], rows))
    assert "leser, worker" in down and "chat" in weak


def test_ports():
    # An exposed but unpublished port has an empty address and port 0.
    assert (
        bad(doctor.check_ports([row("chat", publishers=[("127.0.0.1", 8040)]), row("db", publishers=[("", 0)])])) == []
    )
    for address in ("0.0.0.0", "::", "192.168.1.5"):
        assert bad(doctor.check_ports([row("chat", publishers=[(address, 8040)])]))


def test_models(install):
    present = {"qwen3.5:9b": {}, hardware.STEUERLLM: {}}
    assert bad(doctor.check_models(install, present)) == []
    assert "SteuerLLM ist noch nicht geladen" in bad(doctor.check_models(install, {"qwen3.5:9b": {}}))[0]
    copied = {**present, "qwen3.5:9b": {"remote_host": "https://ollama.com:443"}}
    assert "Cloud" in bad(doctor.check_models(install, copied))[0]
    other = Settings(install.values | {"READ_MODEL": "kimi-k2:cloud", "OLLAMA_URL": "http://192.168.1.5:11434"})
    assert len(bad(doctor.check_models(other, present))) == 2


def test_foreign_ai_address_is_found_and_not_shown(install):
    environment = {"OLLAMA_API_URL": "http://host.docker.internal:11434", "PAPERLESS_API_URL": "http://paperless:8000"}
    config = {"services": {"paperless": {}, "leser": {"environment": environment}}}
    assert bad(doctor.check_addresses(install, config)) == []
    environment["CUSTOM_BASE_URL"] = "https://api.example.org/v1?key=geheim"
    (text,) = bad(doctor.check_addresses(install, config))
    assert "leser: CUSTOM_BASE_URL" in text and "geheim" not in text and "example" not in text


@pytest.mark.skipif(not shutil.which("docker"), reason="needs the docker command, not a running Docker")
def test_compose_file_has_only_local_addresses(install, monkeypatch):
    # A variable of the Windows session must not win over .env.
    monkeypatch.setenv("OLLAMA_URL", "https://ollama.example.org")
    assert bad(doctor.check_addresses(install, doctor.compose_config())) == []
    assert {"paperless", "leser", "worker", "chat", "sicherung"} <= set(doctor.expected_services())


def test_ollama_is_asked_from_inside_a_container(install, monkeypatch):
    asked = []
    monkeypatch.setattr(doctor, "compose", lambda *a, **k: asked.append(a) or SimpleNamespace(returncode=1))
    assert bad(doctor.check_ollama_from_container(install, [row("chat", "exited", "")])) == [] and asked == []
    assert bad(doctor.check_ollama_from_container(install, [row("chat")]))
    assert asked[0][:3] == ("exec", "-T", "chat") and asked[0][-1] == "http://host.docker.internal:11434"


def test_inbox_counts_only_old_files(install):
    inbox = install.dir("INBOX_DIR")
    for name in ("unterordner/belege.zip", "rechnung.pdf", "desktop.ini"):
        (inbox / name).parent.mkdir(exist_ok=True)
        (inbox / name).touch()
    created = (inbox / "rechnung.pdf").stat().st_mtime
    os.utime(inbox / "rechnung.pdf", (0, 0))  # an old file that was copied here just now
    assert bad(doctor.check_inbox(install, created + 60)) == []
    (text,) = bad(doctor.check_inbox(install, created + 700))
    assert "2 Dateien" in text and "Zip" in text and "rechnung" not in text


@pytest.mark.parametrize(
    ("last", "installed", "ok"),
    [
        (NOW - timedelta(days=2), "2026-01-01", True),
        (NOW - timedelta(days=4), "2026-01-01", False),
        (None, "2026-03-09", True),  # the first night is still to come
        (None, "2026-01-01", False),
        (NOW.replace(tzinfo=None), "2026-01-01", True),
    ],
)
def test_backup_age(install, monkeypatch, last, installed, ok):
    (install.data_dir / "ordner.json").write_text(json.dumps({"seit": installed}), "utf-8")
    monkeypatch.setattr(backup, "last_success", lambda s: last)
    assert (bad(doctor.check_backup(install, NOW)) == []) is ok


def test_space(install, monkeypatch):
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda drive: SimpleNamespace(free=50e9))
    assert bad(doctor.check_space(install)) == []
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda drive: SimpleNamespace(free=5e9))
    assert bad(doctor.check_space(install))


def test_start_page(install, monkeypatch):
    assert bad(doctor.check_startpage(install)) == []
    last = [{"time": "", "route": "/api/zahlen", "type": name} for name in ("KeyError", "KeyError", "ValueError")]
    monkeypatch.setattr(startpage, "errors", lambda s: {"since": NOW.isoformat(), "count": 3, "last": last})
    (text,) = bad(doctor.check_startpage(install))
    assert "3 Fehler (KeyError, ValueError)" in text
    monkeypatch.setattr(startpage, "running", lambda s: False)
    (text,) = bad(doctor.check_startpage(install))
    assert "läuft nicht" in text


def test_missing_folder(install):
    assert bad(doctor.check_folders(install)) == []
    install.dir("REPORT_DIR").rmdir()
    assert any(wizard.LABELS["REPORT_DIR"] in text for text in bad(doctor.check_folders(install)))


def test_document_counts(install, monkeypatch):
    class Paperless:
        fields = {model.STATUS: {"id": 8, "extra_data": {"select_options": [{"id": "x1", "label": model.PRUEFEN}]}}}

        def __init__(self, *args, **kwargs):
            pass

        def get(self, path, **params):
            return {"count": 3 if json.loads(params.get("custom_field_query", "0")) == [8, "exact", "x1"] else 7}

    monkeypatch.setattr(doctor, "Paperless", Paperless)
    (line,) = doctor.check_documents(install)
    assert line.ok and "gelesen werden: 7" in line.text and "(„prüfen“): 3" in line.text


def test_steps_that_failed_in_the_last_round(install):
    """Without this a missing Excel overview had no reason that anybody could see."""
    assert bad(doctor.check_last_round(install)) == []
    folder = install.data_dir / "worker"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "worker.json").write_text('{"fehler": []}', "utf-8")
    assert bad(doctor.check_last_round(install)) == []
    (folder / "worker.json").write_text('{"fehler": ["Übersicht", "Tabellen"]}', "utf-8")
    (text,) = bad(doctor.check_last_round(install))
    assert "Übersicht, Tabellen" in text and "start.cmd" in text


@pytest.mark.parametrize(("in_archive", "in_backup", "ok"), [(0, True, False), (0, False, True), (5, True, True)])
def test_empty_archive_with_a_full_backup_points_to_restore(install, monkeypatch, in_archive, in_backup, ok):
    class Paperless:
        fields = {model.STATUS: {"id": 8, "extra_data": {"select_options": [{"id": "x1", "label": model.PRUEFEN}]}}}

        def __init__(self, *args, **kwargs): ...

        def get(self, path, **params):
            return {"count": in_archive}

    folder = install.dir("BACKUP_DIR")
    originals = folder / "stand-b" / "archiv" / "originals" / "2025"
    originals.mkdir(parents=True)
    (folder / "letzte-sicherung.txt").write_text("2025-01-01T00:00:00Z\nabc\nstand-b\n", "utf-8")
    if in_backup:
        (originals / "Beleg.pdf").touch()
    monkeypatch.setattr(doctor, "Paperless", Paperless)
    assert (bad(doctor.check_documents(install)) == []) is ok


def test_not_set_up_yet(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    assert doctor.run(settings.load()) == 1
    assert "start.cmd" in capsys.readouterr().out


def test_failing_checks_end_with_1_and_show_nothing_secret(install, monkeypatch, capsys):
    """Everything that talks to the outside fails with a message full of secrets."""

    def broken(*args, **kwargs):
        raise RuntimeError(" ".join(SECRETS.values()))

    (install.dir("INBOX_DIR") / "Kontoauszug.zip").touch()
    for name in ("containers", "expected_services", "compose_config", "compose", "Paperless"):
        monkeypatch.setattr(doctor, name, broken)
    monkeypatch.setattr(doctor, "docker_running", lambda: True)
    monkeypatch.setattr(doctor.hardware, "installed", lambda s: {})
    assert doctor.run(install) == 1
    out = "".join(capsys.readouterr())
    assert "geheim" not in out and "Kontoauszug" not in out
    assert out.count("konnte nicht geprüft werden") == 5


def test_everything_fine_ends_with_0_and_every_line_has_its_name(install, monkeypatch):
    names = ["chat", "db"]
    monkeypatch.setattr(doctor, "docker_running", lambda: True)
    monkeypatch.setattr(doctor, "expected_services", lambda: names)
    monkeypatch.setattr(doctor, "containers", lambda: [row(n) for n in names])
    monkeypatch.setattr(doctor, "compose_config", lambda: {"services": {}})
    monkeypatch.setattr(doctor, "compose", lambda *a, **k: SimpleNamespace(returncode=0, stdout=""))
    monkeypatch.setattr(doctor, "check_documents", lambda s: [])
    monkeypatch.setattr(doctor, "check_space", lambda s: [])
    monkeypatch.setattr(doctor.hardware, "installed", lambda s: {"qwen3.5:9b": {}, hardware.STEUERLLM: {}})
    assert doctor.run(install) == 0
    found = {line.check for line in doctor.lines(install)}
    assert found >= {
        "ordner",
        "eingang",
        "sicherung",
        "startseite",
        "modelle",
        "docker",
        "dienste",
        "netz",
        "durchgang",
    }
    assert "" not in found
