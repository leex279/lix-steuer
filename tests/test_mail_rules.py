import pytest
import yaml

from steuer import mail, provision
from steuer.paperless import PaperlessError
from steuer.settings import ROOT

SECRET = "abcd efgh ijkl mnop"


def default_rules() -> dict[str, dict]:
    return dict(mail.rules(yaml.safe_load((ROOT / "config" / "mailregeln.yaml").read_text("utf-8"))))


def test_every_subject_word_has_its_rule():
    words = {"Rechnung", "Invoice", "Beleg", "Quittung", "Receipt", "Abrechnung", "Bescheid"}
    assert {r["filter_subject"] for r in default_rules().values()} == words
    assert {r["maximum_age"] for r in default_rules().values()} == {30}


def test_images_in_the_text_are_ignored():
    """They are logos and signatures. A PDF in the text is how Apple Mail sends attachments."""
    for rule in default_rules().values():
        if rule["attachment_type"] == mail.INLINE_TOO:
            assert rule["filter_attachment_filename_include"] == "*.pdf"
    # Only a catch-all for mails without real attachments, so it comes after the normal rule.
    kinds = [r["attachment_type"] for r in default_rules().values()]
    assert kinds[:2] == [mail.REAL_ATTACHMENTS, mail.INLINE_TOO]


def test_rules_by_sender():
    rules = dict(mail.rules({"betreff": None, "absender": ["hausverwaltung-beispiel.de"], "tage": 7}))
    assert {r["filter_from"] for r in rules.values()} == {"hausverwaltung-beispiel.de"}
    assert not any("filter_subject" in r for r in rules.values())


class FakePaperless:
    def __init__(self, good: str):
        self.good, self.stored, self.rules = good, [], []

    def post(self, path, data):
        if path == "mail_accounts/test/" and data["password"] != self.good:
            raise PaperlessError(400, "POST", path)
        if path == "mail_accounts/":
            self.stored.append(data)
        if path == "mail_rules/":
            self.rules.append(data)
        return {**data, "id": 1}

    def by_name(self, path):
        return {}


@pytest.fixture
def dialog(monkeypatch):
    def run(answers: list[str], passwords: list[str], good: str, labels: bool | None = True) -> FakePaperless:
        paperless, answers, passwords = FakePaperless(good), iter(answers), iter(passwords)
        monkeypatch.setattr(provision, "admin", lambda *_, **__: paperless)
        monkeypatch.setattr(mail, "keeps_labels", lambda login: labels)
        monkeypatch.setattr("builtins.input", lambda _="": next(answers))
        monkeypatch.setattr(mail.getpass, "getpass", lambda _="": next(passwords))
        mail.add(None)
        return paperless

    return run


def test_gmail_password_loses_its_spaces_and_is_never_shown(dialog, capsys):
    paperless = dialog(["1", "post@example.org", "n"], [SECRET], SECRET.replace(" ", ""))
    assert [a["imap_server"] for a in paperless.stored] == ["imap.gmail.com"]
    assert {r["action"] for r in paperless.rules} == {mail.TAG}
    shown = capsys.readouterr()
    assert "abcd" not in shown.out + shown.err
    assert "apppasswords" in shown.out


def test_wrong_password_is_not_stored(dialog, capsys):
    paperless = dialog(["2", "post@example.org", "n", "n"], ["falsch"], "richtig")
    assert paperless.stored == []
    assert "falsch" not in capsys.readouterr().out


def test_second_try_after_a_typo(dialog):
    paperless = dialog(["3", "post@example.org", "j", "post@example.org", "n"], ["falsch", "richtig"], "richtig")
    assert [a["password"] for a in paperless.stored] == ["richtig"]


def test_other_provider_is_always_encrypted(dialog):
    paperless = dialog(["4", "a@example.org", "imap.example.org", "143", "", "n"], ["x"], "x")
    paperless_ssl = dialog(["4", "a@example.org", "imap.example.org", "", "a", "n"], ["x"], "x")
    assert [a["imap_security"] for a in paperless.stored] == [mail.STARTTLS]
    assert [(a["imap_security"], a["imap_port"]) for a in paperless_ssl.stored] == [(mail.SSL, 993)]


def test_flag_replaces_the_label_where_labels_are_missing(dialog, capsys):
    paperless = dialog(["2", "post@example.org", "n"], ["x"], "x", labels=False)
    assert {r["action"] for r in paperless.rules} == {mail.FLAG}
    assert "Stern" in capsys.readouterr().out


def test_disconnect_deletes_only_this_mailbox():
    deleted = []

    class Archive:
        def by_name(self, path):
            assert path == "mail_accounts/"
            return {"a@example.org": {"id": 3}, "b@example.org": {"id": 4}}

        def delete(self, path):
            deleted.append(path)

    assert mail.disconnect(Archive(), "b@example.org") and deleted == ["mail_accounts/4/"]
    assert not mail.disconnect(Archive(), "c@example.org") and len(deleted) == 1


def test_login_hides_the_password_in_error_messages():
    assert "geheim" not in repr(mail.Login("a", "b", 993, mail.SSL, "a", "geheim"))
