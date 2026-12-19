"""Mails from a local test server end up in the archive exactly once, and the mailbox keeps everything."""

from __future__ import annotations

import imaplib
import io
import re
import smtplib
import time
import uuid
from dataclasses import replace
from email.message import EmailMessage

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from steuer import mail, model
from steuer.paperless import Paperless


def pdf() -> bytes:
    buffer = io.BytesIO()
    page = canvas.Canvas(buffer)
    page.drawString(72, 720, f"Testbeleg {uuid.uuid4()}")
    page.save()
    return buffer.getvalue()


def png(width: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, 400), "white").save(buffer, "PNG", dpi=(150, 150))
    return buffer.getvalue()


class Mailbox:
    """One mailbox on the test server, which creates it with the first mail."""

    def __init__(self, settings, admin: Paperless):
        self.admin = admin
        self.smtp, self.imap = int(settings["TESTMAIL_SMTP_PORT"]), int(settings["TESTMAIL_IMAP_PORT"])
        self.address = f"post-{uuid.uuid4().hex[:8]}@example.org"
        # Paperless and the test reach the server by different names.
        self.login = mail.Login(self.address, "testmail", 3143, mail.PLAIN, self.address, self.address)
        self.account = 0

    def send(self, subject: str, *files: tuple[str, bytes, str], sender: str = "firma@example.org") -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = sender, self.address, subject
        message.set_content("Guten Tag, anbei die Datei.")
        for name, content, disposition in files:
            kind = {"pdf": ("application", "pdf"), "png": ("image", "png")}.get(name[-3:], ("application", "zip"))
            message.add_attachment(content, maintype=kind[0], subtype=kind[1], filename=name, disposition=disposition)
        with smtplib.SMTP("127.0.0.1", self.smtp) as server:
            server.send_message(message)

    def connect(self, action: int = mail.TAG, **kwargs) -> None:
        # The test project also looks by itself at every full minute. Together both would take the same mail.
        while not 5 < time.time() % 60 < 30:
            time.sleep(0.5)
        self.account = mail.connect(self.admin, self.login, action, **kwargs)
        self.settle()

    def fetch(self) -> None:
        self.admin.post(f"mail_accounts/{self.account}/process/", {})
        self.settle()

    def settle(self) -> None:
        """Wait until the mail run and all documents and labels that follow from it are finished."""
        time.sleep(2)
        end = time.monotonic() + 60
        while self.admin.get("tasks/", is_complete="false", page_size=1)["count"]:
            assert time.monotonic() < end, "Paperless is still busy"
            time.sleep(0.5)
        time.sleep(2)

    def wait_for_label(self, subject: str) -> None:
        """It comes a moment after the document. Until then the mail is taken again, and a mailbox that is disconnected
        never gets it."""
        end = time.monotonic() + 30
        while not self.flags()[subject]:
            assert time.monotonic() < end, "the mail got no label"
            time.sleep(0.5)

    def flags(self) -> dict[str, set[str]]:
        """Flags of each mail by subject, read without marking anything as read."""
        result = {}
        with imaplib.IMAP4("127.0.0.1", self.imap) as server:
            server.login(self.address, self.address)
            server.select("INBOX", readonly=True)
            for number in server.search(None, "ALL")[1][0].split():
                _, data = server.fetch(number, "(FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT)])")
                text = b" ".join(part if isinstance(part, bytes) else b" ".join(part) for part in data).decode()
                subject = re.search(r"Subject: (.*?)\r\n", text)[1]
                result[subject] = set(re.search(r"FLAGS \(([^)]*)\)", text)[1].split()) - {"\\Recent"}
        return result

    def drop_labels(self) -> None:
        with imaplib.IMAP4("127.0.0.1", self.imap) as server:
            server.login(self.address, self.address)
            server.select("INBOX")
            server.store("1:*", "-FLAGS", f"({mail.LABEL})")


@pytest.fixture
def mailbox(settings, admin):
    if not settings.get("TESTMAIL_IMAP_PORT"):
        pytest.skip("The test project has no mail server (TESTMAIL_IMAP_PORT).")
    before = {d["id"] for d in admin.all("documents/")}
    box = Mailbox(settings, admin)
    yield box
    if box.account:
        admin.delete(f"mail_accounts/{box.account}/")
    if new := [d["id"] for d in admin.all("documents/") if d["id"] not in before]:
        for id in new:
            admin.delete(f"documents/{id}/")
        admin.post("trash/", {"action": "empty", "documents": new})


def arrived(admin: Paperless, name: str) -> int:
    """How often Paperless took this file from a mail, refused duplicates included."""
    tasks = admin.all("tasks/", task_type="consume_file", trigger_source="email_consume")
    return sum(name in str(t["input_data"]) for t in tasks)


def documents(admin: Paperless) -> dict[str, dict]:
    return {d["original_file_name"]: d for d in admin.all("documents/")}


def test_one_mail_with_two_words_becomes_one_document(admin, mailbox):
    name = f"{uuid.uuid4().hex}.pdf"
    subject = "Rechnung und Quittung 4711"  # two rules match
    mailbox.send(subject, (name, pdf(), "attachment"))
    mailbox.send("Einladung zum Sommerfest", ("einladung.pdf", pdf(), "attachment"))
    mailbox.connect()
    mailbox.wait_for_label(subject)
    assert arrived(admin, name) == 1
    # Now the label keeps the second rule away, also in later runs.
    mailbox.fetch()
    mailbox.fetch()
    assert arrived(admin, name) == 1

    found = documents(admin)
    assert name in found
    assert "einladung.pdf" not in found
    assert not any(file.endswith(".eml") for file in found)
    assert found[name]["tags"] == [admin.by_name("tags/")[model.TAG_READ]["id"]]
    # Nothing deleted, moved or marked as read.
    assert mailbox.flags() == {subject: {mail.LABEL}, "Einladung zum Sommerfest": set()}


def test_lost_label_does_not_create_a_second_document(admin, mailbox):
    name = f"{uuid.uuid4().hex}.pdf"
    mailbox.send("Rechnung und Quittung", (name, pdf(), "attachment"))
    mailbox.connect()
    mailbox.wait_for_label("Rechnung und Quittung")
    mailbox.drop_labels()
    mailbox.fetch()
    # The second rule took the mail again. The check that runs every minute may have done so too ...
    assert arrived(admin, name) >= 2
    assert [d["original_file_name"] for d in admin.all("documents/")].count(name) == 1  # ... and was refused


def test_only_documents_are_taken(admin, mailbox):
    apple, photo, logo, other = (f"{uuid.uuid4().hex}.{end}" for end in ("pdf", "png", "png", "zip"))
    mailbox.send("Invoice 1", (apple, pdf(), "inline"), (logo, png(601), "inline"))
    mailbox.send("Beleg 2", (photo, png(602), "attachment"), (other, b"PK\x05\x06" + bytes(18), "attachment"))
    mailbox.connect()
    mailbox.fetch()
    found = documents(admin)
    assert apple in found and photo in found
    assert logo not in found and other not in found


def test_server_without_labels_gets_a_flag(admin, mailbox):
    name = f"{uuid.uuid4().hex}.pdf"
    mailbox.send("Rechnung und Beleg", (name, pdf(), "attachment"))
    mailbox.connect(mail.FLAG)
    mailbox.wait_for_label("Rechnung und Beleg")
    mailbox.fetch()
    assert arrived(admin, name) == 1
    assert mailbox.flags() == {"Rechnung und Beleg": {"\\Flagged"}}


def test_changed_rules_reach_only_connected_mailboxes(admin, mailbox, tmp_path, monkeypatch):
    file = tmp_path / "mailregeln.yaml"
    file.write_text("betreff: [Rechnung, Beleg]\nabsender: [strom@example.org]\ntage: 14\n", "utf-8")
    mailbox.send("Hallo")
    mailbox.connect(rules_file=file)
    foreign = admin.post("mail_accounts/", {**mail._account(mailbox.login), "name": f"{mailbox.address} privat"})["id"]

    def own() -> dict[str, dict]:
        prefix = f"{mailbox.address}: "
        rules = admin.all("mail_rules/")
        return {r["name"].removeprefix(prefix): r for r in rules if r["account"] == mailbox.account}

    try:
        before = own()
        assert before["von strom@example.org"]["filter_from"] == "strom@example.org"
        assert {r["maximum_age"] for r in before.values()} == {14}

        writes = []
        original = Paperless.request
        monkeypatch.setattr(
            Paperless,
            "request",
            lambda self, method, path, **kw: (
                writes.append(path) if method != "GET" else None,
                original(self, method, path, **kw),
            )[1],
        )
        mail.sync_rules(admin, file)
        assert writes == []

        file.write_text("betreff: [Rechnung, Nachweis]\n", "utf-8")
        mail.sync_rules(admin, file)
        after = own()
        assert {name.removesuffix(" (PDF im Text)") for name in after} == {"Rechnung", "Nachweis"}
        assert after["Rechnung"]["id"] == before["Rechnung"]["id"]
        assert not [r for r in admin.all("mail_rules/") if r["account"] == foreign]
    finally:
        admin.delete(f"mail_accounts/{foreign}/")


def test_disconnected_mailbox_is_left_alone_and_can_come_back(admin, mailbox):
    first, second = (f"{uuid.uuid4().hex}.pdf" for _ in range(2))
    mailbox.send("Rechnung 1", (first, pdf(), "attachment"))
    mailbox.connect()
    mailbox.wait_for_label("Rechnung 1")
    account, mailbox.account = mailbox.account, 0
    assert mail.disconnect(admin, mailbox.address)
    assert mailbox.address not in admin.by_name("mail_accounts/")
    assert not [r for r in admin.all("mail_rules/") if r["account"] == account]

    mailbox.send("Rechnung 2", (second, pdf(), "attachment"))
    time.sleep(65)  # Paperless looks every minute here
    mailbox.settle()
    assert arrived(admin, second) == 0
    assert first in documents(admin)
    assert mailbox.flags() == {"Rechnung 1": {mail.LABEL}, "Rechnung 2": set()}

    mailbox.connect()
    found = [d["original_file_name"] for d in admin.all("documents/")]
    assert (found.count(first), found.count(second)) == (1, 1)


def test_login_is_checked_before_it_is_stored(admin, mailbox):
    mailbox.send("Hallo")
    assert mail.works(admin, mailbox.login)
    assert not mail.works(admin, replace(mailbox.login, host="gibt-es-nicht.invalid"))
    assert not mail.works(admin, replace(mailbox.login, port=9))
    assert mailbox.address not in admin.by_name("mail_accounts/")


def test_label_support_is_asked_from_the_server(admin, mailbox):
    mailbox.send("Hallo")
    from_here = replace(mailbox.login, host="127.0.0.1", port=mailbox.imap)
    assert mail.keeps_labels(from_here) is True
    assert mail.keeps_labels(replace(from_here, port=9)) is None
