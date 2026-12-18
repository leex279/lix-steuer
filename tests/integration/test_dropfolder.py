"""The drop folder as the user sees it: every file is written and checked from the Windows side."""

from __future__ import annotations

import hashlib
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from steuer import report


def make_pdf(path: Path, text: str, noise: int = 0) -> Path:
    """`noise` is the edge length of a picture that cannot be compressed, to make the file large."""
    page = canvas.Canvas(str(path))
    page.drawString(72, 760, text)
    if noise:
        page.drawImage(ImageReader(Image.effect_noise((noise, noise), 100)), 72, 72, 400, 400)
    page.save()
    return path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archived(settings, wanted: str) -> list[Path]:
    """Originals in the archive folder with this content, found without asking Paperless."""
    originals = settings.dir("ARCHIVE_DIR") / "documents" / "originals"
    return [p for p in originals.rglob("*") if p.is_file() and digest(p) == wanted]


def wait_gone(file: Path, seconds: float) -> None:
    end = time.monotonic() + seconds
    while file.exists():
        assert time.monotonic() < end, f"still in the drop folder after {seconds} seconds"
        time.sleep(0.5)


@pytest.fixture
def inbox(settings) -> Path:
    return settings.dir("INBOX_DIR")


def test_pdf_is_taken_within_a_minute_and_only_once(settings, admin, inbox, tmp_path):
    source = make_pdf(tmp_path / "Rechnung März.pdf", f"Rechnung {time.time_ns()}")
    wanted = digest(source)

    for again in (False, True):
        if again:
            time.sleep(25)  # Paperless must first notice that the old file is gone, it looks every 10 seconds
        target = inbox / source.name
        target.write_bytes(source.read_bytes())
        wait_gone(target, 60)
        assert len(archived(settings, wanted)) == 1


def test_file_in_a_subfolder_is_taken(settings, admin, inbox, tmp_path):
    source = make_pdf(tmp_path / "beleg.pdf", f"Unterordner {time.time_ns()}")
    folder = inbox / "Lindenstraße 12" / "Handwerker"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / source.name).write_bytes(source.read_bytes())
    wait_gone(folder / source.name, 60)
    assert len(archived(settings, digest(source))) == 1


def test_zip_and_mail_stay_and_are_counted_as_left_over(settings, admin, inbox, tmp_path, monkeypatch):
    monkeypatch.setattr(report, "WAITING_SECONDS", 0)
    before = report.waiting_files(inbox)
    name = f"belege-{time.time_ns()}.zip"
    with zipfile.ZipFile(inbox / name, "w") as archive:
        archive.write(make_pdf(tmp_path / "beleg.pdf", "im Zip"), "beleg.pdf")
    mail = inbox / f"Rechnung {time.time_ns()}.EML"
    mail.write_text("Subject: Rechnung\nContent-Type: text/plain\n\nIm Anhang die Rechnung.\n", "utf-8")
    # A PDF dropped later is taken, so the other two had their chance.
    pdf = make_pdf(inbox / "nach dem zip.pdf", f"Nach dem Zip {time.time_ns()}")
    wait_gone(pdf, 60)
    assert (inbox / name).exists()
    assert mail.exists()
    assert report.waiting_files(inbox) == before + 2
    (inbox / name).unlink()
    mail.unlink()


def append_slowly(source: Path, target: Path) -> None:
    """Like a program that writes its file in pieces, for longer than Paperless waits for a quiet file."""
    data = source.read_bytes()
    piece = len(data) // 5 + 1
    with target.open("wb") as file:
        for start in range(0, len(data), piece):
            file.write(data[start : start + piece])
            file.flush()
            time.sleep(5)


def copy_slowly(source: Path, target: Path) -> None:
    """Like Explorer from a slow drive: the size is right from the start, and Windows locks the file until the end."""
    command = ["robocopy", str(source.parent), str(target.parent), source.name, "/IPG:15000", "/NJH", "/NJS", "/NP"]
    started = time.monotonic()
    assert subprocess.run(command, capture_output=True).returncode == 1  # 1 = copied
    assert time.monotonic() - started > 25, "too fast to prove anything"


@pytest.mark.parametrize("write", [append_slowly, copy_slowly])
def test_half_written_file_is_not_taken(settings, admin, inbox, tmp_path, write):
    source = make_pdf(tmp_path / f"{write.__name__}.pdf", f"Langsam {time.time_ns()}", noise=1700)
    failures = admin.get("tasks/", status="failure")
    target = inbox / source.name
    write(source, target)
    wait_gone(target, 420)
    assert len(archived(settings, digest(source))) == 1
    assert admin.get("tasks/", status="failure") == failures
