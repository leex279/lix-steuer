"""Many documents at once on their way through a real installation, with the reader and its model."""

from __future__ import annotations

import time
import uuid

import pytest
from reportlab.pdfgen.canvas import Canvas

from steuer import model, pipeline, reader, worker
from steuer.paperless import Paperless

MANY = 20
PATIENCE = 900  # seconds for all of them; the model needs some for each


def invoice(path, number: int) -> None:
    canvas = Canvas(str(path))
    lines = (
        "Malerbetrieb Beispiel GmbH, Musterstadt",
        f"Rechnung Nr. {uuid.uuid4().hex[:8]}   Datum: {1 + number:02}.03.2025",
        "Objekt: Lindenstraße 12, Musterstadt",
        "Treppenhaus streichen",
        f"Netto {100 + number},00 EUR, 19 % MwSt. {(100 + number) * 0.19:.2f} EUR".replace(".", ","),
        f"Rechnungsbetrag {(100 + number) * 1.19:.2f} EUR".replace(".", ","),
    )
    for n, line in enumerate(lines):
        canvas.drawString(60, 760 - 24 * n, line)
    canvas.save()


@pytest.fixture
def asked(settings):
    """The reader of this installation. Without its service nothing would ever be read."""
    found = reader.of(settings)
    if found.status() is None:
        pytest.skip("The reader does not answer. Start the test project with --apps.")
    return found


def test_many_at_once_are_read_before_they_are_judged(settings, admin, asked, tmp_path):
    client = Paperless(settings.paperless_url, settings["WORKER_TOKEN"])
    mark = uuid.uuid4().hex[:8]
    names = [f"{mark}-{n:02}.pdf" for n in range(MANY)]
    for n, name in enumerate(names):
        invoice(tmp_path / name, n)
    for name in names:
        (settings.dir("INBOX_DIR") / name).write_bytes((tmp_path / name).read_bytes())

    read = admin.by_name("tags/")[model.TAG_READ]["id"]
    reached = dict.fromkeys(names, 0)
    end = time.monotonic() + PATIENCE
    rows: list[dict] = []
    woken: set = set()
    try:
        while True:
            assert time.monotonic() < end, f"at their stations: {sorted(reached.values())}"
            seen = {item["name"]: item for item in pipeline.look(client, asked, settings, woken)["items"]}
            for name in names:
                if name in seen:  # a finished one carries its sender instead of the name of its file
                    place = pipeline.STATIONS.index(seen[name]["station"])
                    assert place >= reached[name], f"{name} went back"
                    assert seen[name]["state"] != pipeline.STUCK, seen[name]["text"]
                    reached[name] = place
            rows = list(admin.all("documents/", original_filename__istartswith=mark))
            for row in rows:
                notes = " ".join(note["note"] for note in row["notes"])
                assert read not in row["tags"] or worker.NOTE not in notes, "judged while the reader still had it"
                assert worker.NOT_READ not in notes, "given up without being read"
            if len(rows) == MANY and all(admin.values(row)[model.STATUS] for row in rows):
                break
            time.sleep(2)
    finally:
        for row in admin.all("documents/", original_filename__istartswith=mark):
            admin.delete(f"documents/{row['id']}/")
