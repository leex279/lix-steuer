"""Back up the test project and restore into a second, freshly set up one with other passwords and another user name."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from steuer import backup, model, provision
from steuer import settings as config
from steuer.paperless import Paperless

MAIL_PASSWORD = "Postfach-Kennwort-äöü-1"


def make_pdf(path: Path, text: str) -> Path:
    page = canvas.Canvas(str(path))
    page.drawString(72, 760, text)
    page.save()
    return path


def originals(folder: Path) -> list[str]:
    """Checksums of all original documents below a folder, read from the Windows side."""
    return sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file())


def upload(paperless: Paperless, file: Path, **form) -> int:
    task = paperless.wait_task(paperless.upload(file, **form))
    return int(task["related_document_ids"][0] if "related_document_ids" in task else task["related_document"])


def complete_export(settings: config.Settings) -> Path:
    return backup.read_success(settings.dir("BACKUP_DIR") / backup.SUCCESS)[2]


def client(settings: config.Settings) -> Paperless:
    url = settings.paperless_url
    return Paperless(url, Paperless.token(url, settings["ADMIN_USER"], settings["ADMIN_PASSWORD"], wait=120))


def comparable(value) -> str:
    """The export keeps milliseconds, and the person now has the user name of the second installation."""
    text = re.sub(r"(T\d\d:\d\d:\d\d\.\d{3})\d+", r"\1", json.dumps(value))
    return text.replace('"username": "steuer"', '"username": "anna"')


@pytest.fixture(scope="module")
def samples(settings, admin, tmp_path_factory) -> list[int]:
    """Documents with all eight fields, a note and a mailbox."""
    provision.run(settings)
    admin.refresh()
    folder = tmp_path_factory.mktemp("belege")
    labels = {name: list(options.values()) for name, options in _labels(admin).items()}
    sender = admin.post("correspondents/", {"name": f"Müller & Söhne: Dach/Wand {time.time_ns()}"})["id"]
    kinds = admin.by_name("document_types/")
    result = []
    for i in range(4):
        file = make_pdf(folder / f"beleg {i}.pdf", f"Rechnung {i} {time.time_ns()}")
        title = f'Straße "{i}" 50%? <äöüß>' + " lang" * (20 * (i == 3))
        kind = kinds[model.DOCUMENT_TYPES[i]]["id"]
        number = upload(admin, file, title=title, created=f"2025-0{i + 1}-15", correspondent=sender, document_type=kind)
        admin.set_values(
            number,
            {
                model.KATEGORIE: labels[model.KATEGORIE][i],
                model.OBJEKT: labels[model.OBJEKT][-1],
                model.JAHR: 2025 - i % 2,
                model.BRUTTO: Decimal("1415.86") + i,
                model.NETTO: Decimal("1189.80") + i,
                model.MWST: Decimal("226.06"),
                model.NUMMER: f"RE/2025-00{i}",
                model.STATUS: model.STATES[i],
            },
        )
        admin.post(f"documents/{number}/notes/", {"note": f"Notiz {i} mit Umlaut ü"})
        result.append(number)
    account = {
        "name": f"Testpostfach {time.time_ns()}",
        "imap_server": "testmail",
        "imap_port": 3143,
        "imap_security": 1,
        "username": "test",
        "password": MAIL_PASSWORD,
        "character_set": "UTF-8",
    }
    mailbox = admin.post("mail_accounts/", account)["id"]
    yield result
    admin.delete(f"mail_accounts/{mailbox}/")
    for number in result:
        admin.delete(f"documents/{number}/")


def _labels(paperless: Paperless) -> dict[str, dict[str, str]]:
    return {
        name: {o["id"]: o["label"] for o in field["extra_data"]["select_options"]}
        for name, field in paperless.fields.items()
        if field["data_type"] == "select"
    }


@pytest.fixture(scope="module")
def target(settings):
    """A second installation, already set up, whose numbers for accounts and tags differ from the first one."""
    script = [sys.executable, str(config.ROOT / "scripts" / "testprojekt.py")]
    name = ["--name", "steuer-test-ziel"]
    port = ["--port", str(int(settings["PORT_ARCHIV"]) + 10)]
    try:
        env = subprocess.run([*script, "up", *name, *port], check=True, stdout=subprocess.PIPE, encoding="utf-8").stdout
        yield Path(env.strip())
    finally:
        subprocess.run([*script, "down", *name], check=True)


def test_backup_and_restore(settings, admin, samples, target, monkeypatch, capsys):
    with (config.config_dir() / "objekte.yaml").open("a", encoding="utf-8") as file:
        file.write("# nur in der Sicherung\n")
    objects = (config.config_dir() / "objekte.yaml").read_bytes()
    tag = f"Sammlung {time.time_ns()}"
    admin.patch(f"documents/{samples[0]}/", {"tags": [admin.post("tags/", {"name": tag})["id"]]})
    before = {d["id"]: admin.get(f"documents/{d['id']}/", full_perms="true") for d in admin.all("documents/")}
    files_before = {i: admin.get(f"documents/{i}/metadata/") for i in before}
    values_before = {i: admin.values(d) for i, d in before.items()}
    assert all(None not in values_before[i].values() for i in samples)

    backup.backup(settings)

    source = settings.dir("BACKUP_DIR")
    export = complete_export(settings)
    manifest = (export / "archiv" / "manifest.json").read_text("utf-8")
    assert MAIL_PASSWORD not in manifest and not any(
        settings[key] in manifest for key in config.SECRET_KEYS if settings.get(key)
    )
    archive = settings.dir("ARCHIVE_DIR") / "documents" / "originals"
    assert originals(export / "archiv" / "originals") == originals(archive)

    # From here on everything happens in the second installation.
    monkeypatch.setenv("STEUER_ENV", str(target))
    second = client(config.load())
    for name in ("Nur im Ziel", tag):
        second.post("tags/", {"name": name})
    config.save({"ADMIN_USER": "anna"})

    answers = iter(["falsches Kennwort", settings["BACKUP_PASSPHRASE"]])
    monkeypatch.setattr(backup, "getpass", lambda text: next(answers))
    monkeypatch.setattr("builtins.input", lambda text: "ja")
    assert backup.restore(config.load(), source) == len(before)
    output = capsys.readouterr().out
    assert settings["BACKUP_PASSPHRASE"] not in output and "Straße" not in output

    second = client(config.load())
    after = {d["id"]: second.get(f"documents/{d['id']}/", full_perms="true") for d in second.all("documents/")}
    assert after.keys() == before.keys()
    changed = {key for i, old in before.items() for key in old if comparable(after[i][key]) != comparable(old[key])}
    assert changed <= {"modified"}  # Paperless sets it to the time of the import
    assert {i: second.values(d) for i, d in after.items()} == values_before
    for i, old in files_before.items():
        new = second.get(f"documents/{i}/metadata/")
        for key in ("original_checksum", "archive_checksum", "media_filename", "original_size"):
            assert new[key] == old[key], key
    assert originals(config.load().dir("ARCHIVE_DIR") / "documents" / "originals") == originals(archive)
    assert "Nur im Ziel" not in second.by_name("tags/")
    assert (config.config_dir() / "objekte.yaml").read_bytes() == objects

    # `steuer up` continues with the setup. It must repair the accounts without any manual step.
    provision.run(config.load())
    loaded = config.load()
    reader = Paperless(loaded.paperless_url, loaded["CHAT_TOKEN"])
    assert {d["id"] for d in reader.all("documents/")} >= set(samples)
    code = "from paperless_mail.models import MailAccount as M; import os; "
    code += "print(M.objects.filter(password=os.environ['WANTED']).count())"
    result = backup._compose(
        "exec", "-T", "-e", "WANTED", "paperless", "python3", "manage.py", "shell", "-v", "0", "-c", code,
        WANTED=MAIL_PASSWORD,
    )  # fmt: skip
    assert result.stdout.strip() == "1"

    with pytest.raises(backup.BackupError, match="schon Belege"):
        backup.restore(config.load(), source)

    # The own backup of the second installation works, but never overwrites the one of the first.
    backup.backup(config.load())
    config.save({"BACKUP_DIR": str(source)})
    untouched = (source / backup.SUCCESS).read_text("utf-8")
    with pytest.raises(backup.BackupError, match="früheren Installation"):
        backup.backup(config.load())
    assert (source / backup.SUCCESS).read_text("utf-8") == untouched


def test_unchanged_files_are_kept_and_deleted_documents_leave(settings, admin, samples, tmp_path):
    """Two exports take turns, so it takes two backups until the same one is updated again."""
    stamp = f"weg {time.time_ns()}"
    extra = upload(admin, make_pdf(tmp_path / "weg.pdf", stamp), title=stamp, created=date.today().isoformat())
    backup.backup(settings)
    saved = complete_export(settings) / "archiv" / "originals"
    assert len(list(saved.rglob(f"*{stamp}*"))) == 1

    admin.delete(f"documents/{extra}/")
    admin.post("trash/", {"action": "empty", "documents": [extra]})
    # Same size and time but other content: if it is still there afterwards, the file was not copied again.
    file = next(p for p in saved.rglob("*.pdf") if stamp not in p.name)
    times = file.stat()
    file.write_bytes(b"x" * times.st_size)
    os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
    for _ in range(2):
        backup.backup(settings)
    assert complete_export(settings) / "archiv" / "originals" == saved
    assert not list(saved.rglob(f"*{stamp}*"))
    assert file.read_bytes() == b"x" * times.st_size

    file.unlink()
    for _ in range(2):
        backup.backup(settings)
    assert originals(saved) == originals(settings.dir("ARCHIVE_DIR") / "documents" / "originals")


def test_failed_backup_leaves_the_last_good_one_untouched(settings, admin, samples, tmp_path):
    """The exporter works in place. Without the first of two equal names, the second document takes over its file."""
    stamp = f"doppelt {time.time_ns()}"
    files = [make_pdf(tmp_path / f"{i}.pdf", f"{stamp} {i}") for i in range(3)]
    first, second = (upload(admin, file, title=stamp, created="2025-01-01") for file in files[:2])
    last = upload(admin, files[2], title="zuletzt", created="2025-01-02")
    good = backup.backup(settings)
    folder = complete_export(settings)
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    admin.delete(f"documents/{first}/")
    admin.post("trash/", {"action": "empty", "documents": [first]})
    originals = settings.dir("ARCHIVE_DIR") / "documents" / "originals"
    missing = originals / admin.get(f"documents/{last}/metadata/")["media_filename"]
    missing.rename(missing.with_suffix(".weg"))
    try:
        with pytest.raises(backup.BackupError, match="fehlt eine Datei"):
            backup.backup(settings)
    finally:
        missing.with_suffix(".weg").rename(missing)
    assert backup.last_success(settings) == good and complete_export(settings) == folder
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
    for number in (second, last):
        admin.delete(f"documents/{number}/")
