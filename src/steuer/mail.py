"""Mailboxes: login and rules live in Paperless only. Paperless fetches the mails itself, every ten minutes."""

from __future__ import annotations

import getpass
import imaplib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

from . import provision, wizard
from . import settings as config
from .paperless import Paperless, PaperlessError

LABEL = "steuer-ai"
PLAIN, SSL, STARTTLS = 1, 2, 3  # Paperless' numbers for the encryption
FLAG, TAG = 4, 5  # ... and for what happens to a mail after its attachments are stored
REAL_ATTACHMENTS, INLINE_TOO = 1, 2  # ... and for the attachments it looks at
IMAGES = "*.jpg,*.jpeg,*.png,*.tif,*.tiff,*.webp,*.heic"


@dataclass(frozen=True)
class Provider:
    name: str
    host: str
    guide: str


def _united_internet(name: str, site: str) -> str:
    """GMX and WEB.DE belong together and have the same menus."""
    return (
        f"Bitte am PC auf {site} anmelden, dann zwei Schritte:\n"
        "1. Oben auf das Symbol mit Ihren Initialen, dann „E-Mail-Einstellungen“, „POP3/IMAP“:\n"
        "   „POP3- und IMAP-Zugriff erlauben“ einschalten.\n"
        "2. Wieder auf das Symbol, dann „Account verwalten“, „Login & Sicherheit“, ganz unten\n"
        "   „App-Passwörter (für externe Apps)“: ein neues App-Passwort erstellen. Es wird nur einmal angezeigt.\n"
        f"Wird das Postfach lange nicht abgerufen, schaltet {name} den IMAP-Zugriff wieder aus."
    )


PROVIDERS = (
    Provider(
        "Gmail",
        "imap.gmail.com",
        "Google braucht ein App-Passwort. Das normale Passwort funktioniert hier nicht.\n"
        "1. Unter https://myaccount.google.com/security die Bestätigung in zwei Schritten einschalten.\n"
        "2. Unter https://myaccount.google.com/apppasswords ein App-Passwort erstellen. Es wird nur einmal angezeigt.\n"
        "Firmenkonten und Konten mit erweiterter Sicherheit bieten keine App-Passwörter an.",
    ),
    Provider("GMX", "imap.gmx.net", _united_internet("GMX", "www.gmx.net")),
    Provider("WEB.DE", "imap.web.de", _united_internet("WEB.DE", "www.web.de")),
    Provider(
        "Eigene Domain oder anderer Anbieter",
        "",
        "Server, Port und Benutzername stehen in der Hilfe Ihres Anbieters unter „IMAP“.\n"
        "Bietet er App-Passwörter an, nehmen Sie bitte eines davon statt des normalen Passworts.",
    ),
)


# dialog ----------------------------------------------------------------------


def add(settings: config.Settings) -> None:
    """Ask for one or more mailboxes. The password goes to Paperless and nowhere else."""
    try:
        paperless = provision.admin(settings, wait=60)
    except httpx.TransportError:
        raise RuntimeError('Das Archiv antwortet nicht. Bitte zuerst "start.cmd" ausführen.') from None
    while True:
        _add_one(paperless)
        if not wizard.yes("\nNoch ein Postfach anschließen?", default=False):
            return


def _add_one(paperless: Paperless) -> None:
    print("\nWo liegt Ihr Postfach?")
    for number, provider in enumerate(PROVIDERS, 1):
        print(f"  {number}. {provider.name}")
    while (choice := input("Nummer: ").strip()) not in [str(n) for n in range(1, len(PROVIDERS) + 1)]:
        print(f"Bitte eine Zahl von 1 bis {len(PROVIDERS)} eingeben.")
    provider = PROVIDERS[int(choice) - 1]
    print(f"\n{provider.guide}\n")

    while True:
        address = _required("E-Mail-Adresse: ")
        host, port, user = provider.host, 993, address
        if not host:
            host = _required("IMAP-Server (zum Beispiel imap.ihre-domain.de): ")
            port = _port()
            user = input(f"Benutzername [{address}]: ").strip() or address
        password = getpass.getpass("App-Passwort (bleibt beim Tippen unsichtbar): ")
        print("Die Verbindung wird geprüft ...")
        try:
            print(attach(paperless, provider, address, password, host, port, user))
            return
        except LoginFailed as e:
            print(e)
        if not wizard.yes("Noch einmal versuchen?"):
            return


def _required(question: str) -> str:
    while not (answer := input(question).strip()):
        print("Bitte etwas eingeben.")
    return answer


def _port() -> int:
    while True:
        answer = input("Port [993]: ").strip() or "993"
        if answer.isdigit() and 0 < int(answer) < 65536:
            return int(answer)
        print("Bitte eine Zahl eingeben, meistens 993.")


# Paperless -------------------------------------------------------------------


class LoginFailed(Exception):
    def __str__(self) -> str:
        return (
            "Das hat nicht geklappt. Entweder stimmt das Passwort nicht, oder der Server ist so nicht erreichbar.\n"
            "Bitte prüfen: Ist IMAP eingeschaltet? Ist es ein App-Passwort? Stimmt die Adresse?"
        )


def attach(
    paperless: Paperless, provider: Provider, address: str, password: str, host: str, port: int, user: str
) -> str:
    """Test the login, store it and say what happens now. The same rules for the dialog and the start page."""
    password = password.strip()
    if provider.name == "Gmail":
        password = password.replace(" ", "")  # Google shows it in groups of four
    # Port 143 starts in plain text and then switches to encryption. Nothing is ever sent unencrypted.
    login = Login(address, host, port, STARTTLS if port == 143 else SSL, user, password)
    if not works(paperless, login):
        raise LoginFailed
    labels = keeps_labels(login)
    connect(paperless, login, FLAG if labels is False else TAG)
    text = (
        "Das Postfach ist angeschlossen. Ab jetzt schaut das Archiv alle zehn Minuten nach neuen Belegen,\n"
        "beim ersten Mal auch in den letzten Wochen. Welche Mails zählen, steht in config/mailregeln.yaml.\n"
    )
    if labels is False:
        return text + (
            "Dieses Postfach kann sich keine eigenen Labels merken. Archivierte Mails bekommen deshalb die Markierung\n"
            "mit dem Stern oder Fähnchen. Mails, die Sie selbst so markieren, werden nicht mehr geholt."
        )
    text += f"Archivierte Mails bekommen das Label „{LABEL}“."
    if labels is None:
        text += "\nOb das Postfach Labels behält, ließ sich nicht prüfen. Doppelt abgelegt wird auch ohne sie nichts."
    return text


def accounts(paperless: Paperless) -> list[dict]:
    """Every mailbox with what is needed to renew its password."""
    by_host = {p.host: p.name for p in PROVIDERS if p.host}
    return [
        {
            "address": account["name"],
            "provider": by_host.get(account["imap_server"], PROVIDERS[-1].name),
            "host": account["imap_server"],
            "port": account["imap_port"],
            "user": account["username"],
        }
        for account in paperless.all("mail_accounts/")
    ]


@dataclass(frozen=True)
class Login:
    address: str
    host: str
    port: int
    security: int
    user: str
    password: str

    def __repr__(self) -> str:
        return "Login(...)"  # never show the password in a traceback


def works(paperless: Paperless, login: Login) -> bool:
    """Paperless tries the login itself, because it is the one that fetches mails later."""
    try:
        paperless.post("mail_accounts/test/", _account(login))
        return True
    except PaperlessError as e:
        # 400: login refused. 500: Paperless does not catch an unknown server name or a closed port.
        if e.status in (400, 500):
            return False
        raise
    except httpx.TimeoutException:
        return False  # the server does not answer at all


def connect(paperless: Paperless, login: Login, action: int, rules_file: Path | None = None) -> int:
    """Store the login and the rules and fetch for the first time. Repeating it renews the password."""
    existing = paperless.by_name("mail_accounts/").get(login.address)
    if existing:
        account = paperless.patch(f"mail_accounts/{existing['id']}/", _account(login))
    else:
        account = paperless.post("mail_accounts/", _account(login))
    _write_rules(paperless, account, action, rules_file)
    paperless.post(f"mail_accounts/{account['id']}/process/", {})
    return account["id"]


def disconnect(paperless: Paperless, address: str) -> bool:
    """Forget a mailbox with its password. The archive deletes its rules too and keeps the documents. Nothing changes in
    the mailbox itself. False if there is none with this address."""
    account = paperless.by_name("mail_accounts/").get(address)
    if account:
        paperless.delete(f"mail_accounts/{account['id']}/")
    return bool(account)


def _account(login: Login) -> dict:
    return {
        "name": login.address,
        "imap_server": login.host,
        "imap_port": login.port,
        "imap_security": login.security,
        "username": login.user,
        "password": login.password,
    }


def keeps_labels(login: Login) -> bool | None:
    """Gmail has labels of its own. Other servers announce with \\* that they store any keyword. None: unknown."""
    try:
        kind = imaplib.IMAP4_SSL if login.security == SSL else imaplib.IMAP4
        with kind(login.host, login.port, timeout=20) as server:
            if login.security == STARTTLS:
                server.starttls()
            if "X-GM-EXT-1" in server.capabilities:
                return True
            server.login(login.user, login.password)
            server.select("INBOX")
            return b"\\*" in (server.response("PERMANENTFLAGS")[1][0] or b"")
    except (OSError, imaplib.IMAP4.error, UnicodeError):
        return None


# rules -----------------------------------------------------------------------


def sync_rules(paperless: Paperless, rules_file: Path | None = None) -> None:
    """Apply changes of mailregeln.yaml, but only to mailboxes connected with `steuer mail add`."""
    for account in list(paperless.all("mail_accounts/")):
        if own := _own_rules(paperless, account):
            _write_rules(paperless, account, next(iter(own.values()))["action"], rules_file)


def _own_rules(paperless: Paperless, account: dict) -> dict[str, dict]:
    rules = paperless.by_name("mail_rules/")
    return {name: r for name, r in rules.items() if r["account"] == account["id"] and name.startswith(_name(account))}


def _write_rules(paperless: Paperless, account: dict, action: int, rules_file: Path | None) -> None:
    rules_file = rules_file or config.config_dir() / "mailregeln.yaml"
    existing = _own_rules(paperless, account)
    wanted = dict(rules(yaml.safe_load(rules_file.read_text("utf-8"))))
    for order, (name, filters) in enumerate(wanted.items(), 1):
        rule = {
            **filters,
            "account": account["id"],
            "order": order,
            "action": action,
            "action_parameter": LABEL if action == TAG else None,
            "assign_title_from": 2,  # file name, until the reader finds a better one
            "consumption_scope": 1,  # attachments only, so an amount is not counted twice
            "owner": None,
        }
        provision.ensure(paperless, "mail_rules/", existing, _name(account) + name, rule)
    for name, rule in existing.items():
        if name.removeprefix(_name(account)) not in wanted:
            paperless.delete(f"mail_rules/{rule['id']}/")


def _name(account: dict) -> str:
    return f"{account['name']}: "


def rules(data: dict) -> Iterator[tuple[str, dict]]:
    """Name and filters of each rule. A Paperless rule takes only one word for the subject."""
    filters = [(word, {"filter_subject": word}) for word in data.get("betreff") or ()]
    filters += [(f"von {sender}", {"filter_from": sender}) for sender in data.get("absender") or ()]
    for name, condition in filters:
        condition = {**condition, "maximum_age": int(data.get("tage", 30))}
        yield (
            name,
            {
                **condition,
                "filter_attachment_filename_include": f"*.pdf,{IMAGES}",
                "attachment_type": REAL_ATTACHMENTS,
            },
        )
        # Apple Mail sends a PDF as part of the text. Images in the text are logos, so this rule takes only PDF.
        yield (
            f"{name} (PDF im Text)",
            {**condition, "filter_attachment_filename_include": "*.pdf", "attachment_type": INLINE_TOO},
        )


# commands --------------------------------------------------------------------


def register(commands) -> None:
    sub = commands.add_parser("mail", help="Postfächer anschließen").add_subparsers(
        dest="mail_command", required=True, metavar="BEFEHL"
    )
    sub.add_parser("add", help="Ein Postfach anschließen oder sein Passwort erneuern").set_defaults(run=_add)
    sub.add_parser("list", help="Angeschlossene Postfächer zeigen").set_defaults(run=_list)


def _add(args) -> None:
    wizard.need_window()
    add(config.load())


def _list(args) -> None:
    paperless = provision.admin(config.load(), wait=60)
    accounts = list(paperless.all("mail_accounts/"))
    for account in accounts:
        print(f"{account['name']}  ({account['imap_server']}, {len(_own_rules(paperless, account))} Regeln)")
    if not accounts:
        print("Noch kein Postfach angeschlossen. Anschließen mit:  uv run steuer mail add")
