from __future__ import annotations

import subprocess
from datetime import UTC, datetime

import pytest

from steuer import backup
from steuer.settings import Settings

ID = "25e21fdd-8617-4db1-8a52-950e5f6710d4"


@pytest.fixture
def settings(tmp_path) -> Settings:
    folders = {key: str(tmp_path / key) for key in ("BACKUP_DIR", "ARCHIVE_DIR", "DATA_DIR")}
    return Settings({**folders, "BACKUP_PASSPHRASE": "geheim-1"})


def content(folder) -> dict:
    return {p.relative_to(folder): (p.read_bytes() if p.is_file() else None) for p in folder.rglob("*")}


@pytest.mark.parametrize("existing", [None, [], ["desktop.ini"]])
def test_new_or_empty_folder_is_taken_over_and_can_be_prepared_again(settings, existing):
    folder = settings.dir("BACKUP_DIR")
    if existing is not None:
        folder.mkdir()
        for name in existing:
            (folder / name).write_text("x")
    backup.prepare_dir(settings)
    assert (folder / backup.MARKER).exists() and (folder / "excel").is_dir()
    assert backup.last_success(settings) is None  # taking over a folder is not a backup

    (folder / "excel" / "liste.xlsx").write_text("Kopie")
    before = content(folder)
    backup.prepare_dir(settings)
    assert content(folder) == before


def test_folder_with_foreign_files_is_refused_and_unchanged(settings):
    folder = settings.dir("BACKUP_DIR")
    (folder / "Urlaub").mkdir(parents=True)
    (folder / "Urlaub" / "strand.jpg").write_bytes(b"1")
    before = content(folder)
    with pytest.raises(backup.BackupError) as error:
        backup.prepare_dir(settings)
    assert content(folder) == before
    assert "Urlaub" not in str(error.value)


def test_last_success_is_the_time_in_the_marker(settings):
    backup.prepare_dir(settings)
    (settings.dir("BACKUP_DIR") / backup.SUCCESS).write_text(f"2026-12-18T13:51:01Z\n{ID}\nstand-b\n")
    assert backup.last_success(settings) == datetime(2026, 12, 18, 13, 51, 1, tzinfo=UTC)


def fake_compose(monkeypatch, code: int, out: str = "", effect=lambda: None):
    def run(*args, **kwargs):
        effect()
        return subprocess.CompletedProcess(args, code, out, "")

    monkeypatch.setattr(backup, "_compose", run)


def test_backup_reports_the_reason_from_the_job(settings, monkeypatch):
    fake_compose(monkeypatch, 3, "Der Sicherungsordner ist nicht erreichbar.\n")
    with pytest.raises(backup.BackupError, match="nicht erreichbar"):
        backup.backup(settings)


def test_backup_that_does_not_arrive_in_the_folder_is_no_success(settings, monkeypatch):
    """Docker can write into its own virtual machine when a drive is missing."""
    fake_compose(monkeypatch, 0)
    with pytest.raises(backup.BackupError, match="nicht im eingestellten Ordner"):
        backup.backup(settings)


def test_secrets_are_not_in_the_command_line(settings, monkeypatch):
    seen = {}

    def run(command, **kwargs):
        seen["command"], seen["env"] = command, kwargs["env"]
        return subprocess.CompletedProcess(command, 0, "0", "")

    monkeypatch.setattr(subprocess, "run", run)
    backup._in_paperless(settings.dir("BACKUP_DIR"), "check", "geheim-1")
    assert seen["env"]["RESTORE_PASSPHRASE"] == "geheim-1"
    assert not any("geheim-1" in part for part in seen["command"])


@pytest.fixture
def saved(settings, tmp_path, monkeypatch):
    """A complete backup folder and a project with its own, different settings."""
    source = tmp_path / "alte sicherung"
    for name, text in {
        "letzte-sicherung.txt": f"2026-12-18T13:51:01Z\n{ID}\nstand-b\n",
        "stand-b/archiv/manifest.json": "[]",
        "stand-b/einstellungen/kategorien.yaml": "alt",
        "stand-b/einstellungen/objekte.yaml": "alt",
        "stand-b/einstellungen/objekte.example.yaml": "alt",
        "stand-b/einstellungen/excel-verbindungen.json": "alt",
    }.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(text)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "kategorien.yaml").write_text("neu")
    (config_dir / "objekte.example.yaml").write_text("neu")
    monkeypatch.setattr(backup.config, "config_dir", lambda: config_dir)
    return source


@pytest.mark.parametrize("answer, expected", [("ja", "alt"), ("nein", "neu")])
def test_settings_come_back_only_after_a_question(settings, saved, monkeypatch, tmp_path, answer, expected):
    monkeypatch.setattr("builtins.input", lambda text: answer)
    backup._restore_settings(settings, saved / "stand-b" / "einstellungen")
    assert (tmp_path / "config" / "kategorien.yaml").read_text() == expected
    assert (tmp_path / "config" / "objekte.yaml").read_text() == "alt"  # was missing, so nothing is lost
    assert (tmp_path / "config" / "objekte.example.yaml").read_text() == "neu"
    assert (settings.data_dir / "worker" / "excel-verbindungen.json").read_text() == "alt"
    kept = settings.data_dir / "einstellungen-vorher" / "kategorien.yaml"
    assert (kept.read_text() == "neu") if answer == "ja" else not kept.exists()


def restore_steps(monkeypatch, codes: dict[str, int]) -> list[str]:
    """Replaces Docker. Returns the list of steps that reached it."""
    steps = []

    def run(*args, **env):
        step = env.get("RESTORE_STEP") or args[0]
        steps.append(step)
        return subprocess.CompletedProcess(args, codes.get(step, 0), "4", "")

    monkeypatch.setattr(backup, "_compose", run)
    return steps


def test_restore_into_an_archive_with_documents_changes_nothing(settings, saved, monkeypatch):
    steps = restore_steps(monkeypatch, {"check": backup.NOT_EMPTY})
    with pytest.raises(backup.BackupError, match="schon Belege"):
        backup.restore(settings, saved)
    assert "stop" not in steps and "restore" not in steps


def test_restore_without_the_right_passphrase_changes_nothing(settings, saved, monkeypatch):
    steps = restore_steps(monkeypatch, {"check": backup.WRONG_PASSPHRASE})
    answers = iter(["falsch", ""])
    monkeypatch.setattr(backup, "getpass", lambda text: next(answers))
    with pytest.raises(backup.BackupError, match="Abgebrochen"):
        backup.restore(settings, saved)
    assert "stop" not in steps and "restore" not in steps


def test_failed_restore_starts_paperless_again_and_keeps_old_files(settings, saved, monkeypatch):
    old = settings.dir("ARCHIVE_DIR") / "documents" / "originals" / "beleg.pdf"
    old.parent.mkdir(parents=True)
    old.write_text("von früher")
    steps = restore_steps(monkeypatch, {"restore": 1})
    monkeypatch.setattr("builtins.input", lambda text: "ja")
    with pytest.raises(backup.BackupError, match="nicht geklappt"):
        backup.restore(settings, saved)
    assert steps[-1] == "up"
    moved = [p for p in settings.dir("ARCHIVE_DIR").rglob("*.pdf")]
    assert len(moved) == 1 and moved[0].read_text() == "von früher" and moved[0] != old


def test_incomplete_backup_is_refused_before_docker_sees_it(settings, saved, tmp_path, monkeypatch):
    """Docker would create a missing folder inside the backup."""
    steps = restore_steps(monkeypatch, {})
    with pytest.raises(backup.BackupError, match="keine vollständige Sicherung"):
        backup.restore(settings, tmp_path)
    (saved / "stand-b" / "archiv" / "manifest.json").unlink()
    with pytest.raises(backup.BackupError, match="fehlt der Ordner stand-b"):
        backup.restore(settings, saved)
    assert steps == []


def test_damaged_marker_is_reported(settings):
    backup.prepare_dir(settings)
    (settings.dir("BACKUP_DIR") / backup.SUCCESS).write_text("gestern\n")
    with pytest.raises(backup.BackupError, match="beschädigt"):
        backup.last_success(settings)
