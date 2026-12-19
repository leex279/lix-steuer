"""Decisions and pictures of the start page against a real Paperless, with the account `worker`."""

from __future__ import annotations

import io
import threading
import time
import uuid
import zipfile
from decimal import Decimal
from types import SimpleNamespace

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from steuer import desk, model, pipeline, startpage, worker
from steuer.paperless import Paperless

CATEGORY = "Werbungskosten"
WORD = {
    "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
    "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="r1" Target="word/document.xml" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/></Relationships>',
    "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    "<w:p><w:r><w:t>TEXT</w:t></w:r></w:p></w:body></w:document>",
}


@pytest.fixture(scope="module")
def client(settings) -> Paperless:
    return Paperless(settings.paperless_url, settings["WORKER_TOKEN"])


@pytest.fixture(scope="module")
def document(admin, client, tmp_path_factory):
    """Add a made-up document that waits for a person. The reader does not get it."""
    added = []
    read = admin.by_name("tags/")[model.TAG_READ]["id"]

    def add(name: str) -> int:
        file = tmp_path_factory.mktemp("belege") / name
        text = f"Musterstadt {uuid.uuid4().hex}"
        if name.endswith(".pdf"):
            canvas = Canvas(str(file))
            canvas.drawString(50, 700, text)
            canvas.save()
        elif name.endswith(".jpg"):
            Image.frombytes("RGB", (64, 64), uuid.uuid4().bytes * 768).resize((640, 640)).save(file)
        else:
            with zipfile.ZipFile(file, "w") as parts:
                for path, content in WORD.items():
                    parts.writestr(path, content.replace("TEXT", text))
        task = client.wait_task(client.upload(file))
        assert str(task["status"]).lower() == "success", task["result_data"]
        added.append(id := task["result_data"]["document_id"])
        tags = admin.get(f"documents/{id}/")["tags"]
        admin.patch(f"documents/{id}/", {"tags": [t for t in tags if t != read]})
        values = {model.KATEGORIE: CATEGORY, model.BRUTTO: Decimal("1583.40"), model.JAHR: 2025}
        client.set_values(id, values | {model.STATUS: model.PRUEFEN})
        return id

    yield add
    for id in added:
        admin.delete(f"documents/{id}/")
    admin.post("trash/", {"action": "empty", "documents": added})


def shown(client, settings, id) -> dict:
    return next(d for d in desk.open_documents(client, settings)["documents"] if d["id"] == id)


def test_decide_step_back_and_conflict(settings, admin, client, document):
    id = document("beleg.pdf")
    client.post(f"documents/{id}/notes/", {"note": f"{worker.NOTE}Es steht kein Betrag im Text."})
    before = shown(client, settings, id)
    assert before["reason"] == "Es steht kein Betrag im Text." and before["values"]["gross"] == "1.583,40"
    sums = desk.numbers(client, settings, 2025)

    typed = before["values"] | {"gross": "1.600,05", "type": "Bescheinigung"}
    result = desk.decide(client, settings, id, before["values"], model.HAND, typed)
    assert "1.600,05 € bei Werbungskosten" in result["message"]
    stored = admin.get(f"documents/{id}/")
    assert admin.values(stored)[model.BRUTTO] == Decimal("1600.05")
    assert admin.by_name("document_types/")["Bescheinigung"]["id"] == stored["document_type"]
    assert admin.values(stored)[model.STATUS] == model.HAND
    after = desk.numbers(client, settings, 2025)
    assert (after["open"], after["counted"]) == (sums["open"] - 1, sums["counted"] + 1)

    undo = result["undo"]
    desk.decide(client, settings, id, undo["seen"], undo["status"], undo["values"])
    assert shown(client, settings, id) == before

    # Somebody decides in the archive while the page still shows the document.
    admin.set_values(id, {model.STATUS: model.ABGELEGT})
    with pytest.raises(desk.Conflict) as e:
        desk.decide(client, settings, id, before["values"], model.HAND, typed)
    assert e.value.document["values"]["status"] == model.ABGELEGT
    assert admin.values(admin.get(f"documents/{id}/"))[model.BRUTTO] == Decimal("1583.40")


@pytest.mark.parametrize(
    ("name", "kinds"),
    [("beleg.pdf", ["application/pdf"]), ("foto.jpg", ["application/pdf", "image/jpeg"]), ("brief.docx", None)],
)
def test_picture_of_every_kind_of_file(client, document, name, kinds):
    id = document(name)
    kind, content = desk.picture(client, id, small=False)
    assert kind in (kinds or desk.PICTURES) and len(content) > 100
    if kind == "application/pdf":
        assert content.startswith(b"%PDF")
    kind, content = desk.picture(client, id, small=True)
    assert kind.startswith("image/") and len(content) > 100


def test_an_upload_is_seen_at_once_although_nothing_was_on_its_way(settings, admin, client):
    """While nothing happens the page asks only for a mark. No file in the folder gives an upload away."""
    page = SimpleNamespace(looking=threading.Lock(), looked=float("-inf"), pipeline={"items": []}, woken=set())
    page.mark = pipeline.mark(client, settings)
    name, file = f"{uuid.uuid4().hex}.pdf", io.BytesIO()
    canvas = Canvas(file)
    canvas.drawString(50, 700, f"Musterstadt {name}")
    canvas.save()
    body = startpage.Body(io.BytesIO(file.getvalue()), len(file.getvalue()))
    startpage.post_document(startpage.Call(page, settings, {}, {"name": name}, body))

    asked, end = startpage.Call(page, settings, {}, {}, body), time.monotonic() + 6
    while name not in [item["name"] for item in startpage.get_pipeline(asked)["items"]]:
        assert time.monotonic() < end, "not seen within six seconds"
        time.sleep(0.5)
    task = next(t for t in admin.all("tasks/", task_type="consume_file") if t["input_data"]["filename"] == name)
    id = admin.wait_task(task["task_id"])["result_data"]["document_id"]
    admin.delete(f"documents/{id}/")
    admin.post("trash/", {"action": "empty", "documents": [id]})
