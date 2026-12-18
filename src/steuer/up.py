"""`steuer up`: from nothing, or from any interrupted state, to a running assistant. Safe to repeat."""

from __future__ import annotations

import secrets
import subprocess
import time
import webbrowser

import httpx

from . import doctor, hardware, wizard
from .settings import SECRET_KEYS, Settings, config_dir, load, save

# Typed by a person, so short groups without characters that look alike.
READABLE = ("ADMIN_PASSWORD", "BACKUP_PASSPHRASE")
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


def register(commands) -> None:
    parser = commands.add_parser("up", help="einrichten und starten, beliebig oft wiederholbar")
    parser.add_argument("--non-interactive", action="store_true", help="nichts fragen, alle Werte aus .env nehmen")
    parser.set_defaults(run=_run)


def _run(args) -> int:
    try:
        return up(interactive=not args.non_interactive)
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen. Beim nächsten Start geht es mit dem weiter, was noch fehlt.")
    except httpx.HTTPError as e:
        print(f"\nEin Dienst antwortet nicht ({type(e).__name__}). Bitte start.cmd noch einmal ausführen.")
    except (RuntimeError, OSError) as e:  # includes PaperlessError and TimeoutError, all with a German message
        print(f"\nDas hat nicht geklappt: {e}")
    return 1


def up(interactive: bool) -> int:
    settings = load()
    if not interactive and (missing := wizard.missing(settings)):
        print("In den Einstellungen fehlt noch:")
        for key in missing:
            print(f'  {key} ({wizard.LABELS[key]}), eintragen mit: uv run steuer config set {key} "D:\\Ordner"')
        return 2
    if not doctor.docker_running():
        raise RuntimeError("Docker Desktop läuft nicht. Bitte starten und noch einmal versuchen.")
    if not settings.values.get("DB_PASSWORD") and _database_exists(settings):
        # The database keeps its first password, so a new one would lock everybody out.
        raise RuntimeError(
            "Auf diesem PC gibt es schon ein Archiv mit diesem Namen, aber die Datei .env mit den Passwörtern fehlt.\n"
            "Bitte die alte .env in diesen Ordner zurücklegen. Für ein zweites, eigenes Archiv zuerst ausführen:\n"
            "uv run steuer config set COMPOSE_PROJECT_NAME steuer2"
        )
    # Written late in the setup, so a setup that was interrupted earlier still counts as the first one.
    first = not (settings.data_dir / "leser.env").exists()
    if interactive and (first or wizard.open_questions(settings)):
        wizard.need_window()
        save(wizard.ask(settings))
        settings = load()
        if first and not (config_dir() / "objekte.yaml").exists():
            wizard.ask_properties(settings)
    if problems := wizard.check_dirs(settings):
        raise RuntimeError("Die Ordner passen noch nicht.\n" + "\n".join(problems))

    _step("Einstellungen und Ordner")
    settings = complete(settings)
    wizard.prepare_dirs(settings)
    write_access_data(settings)
    settings = free_ports(settings, interactive)

    _step("Sprachmodelle")
    hardware.pull(settings)

    _step("Archiv")
    _compose("up", "-d")
    _wait(f"{settings.paperless_url}/accounts/login/", "Das Archiv")
    from . import provision

    provision.run(settings)
    settings = load()  # now with the tokens

    _step("Belegleser und Chat")
    _compose("--profile", "apps", "up", "-d", "--build")
    _wait(f"http://127.0.0.1:{settings['PORT_CHAT']}/health", "Der Chat")
    from . import chat_setup

    chat_setup.run(settings)
    _wait_until_healthy()

    _step("Prüfung")
    result = doctor.run(settings)
    if interactive and first:
        wizard.ask_mail(settings)  # needs the running archive, and the browser must not cover the question yet
    _finish(settings, result, interactive)
    return result


def _step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def complete(settings: Settings) -> Settings:
    """Fill in what nobody has to decide: models for the graphics card and generated passwords."""
    values = settings.values
    changes = {key: "" for key in wizard.EXISTING if key not in values}
    models = hardware.model_settings(hardware.choose(settings), licensed=False)
    changes |= {key: value for key, value in models.items() if not values.get(key)}
    if "TAX_MODEL" in changes:
        changes["TAX_MODEL"] = values.get("READ_MODEL") or models["READ_MODEL"]
        print("Steuerfragen beantwortet Qwen. SteuerLLM lässt sich freischalten mit: uv run steuer privat")
    changes |= new_secrets(settings)
    if changes:
        save(changes)
    return load()


def new_secrets(settings: Settings) -> dict[str, str]:
    """Passwords and keys that do not exist yet. Tokens come later from Paperless."""
    keys = [k for k in sorted(SECRET_KEYS) if not k.endswith("_TOKEN") and not settings.values.get(k)]
    return {k: _readable() if k in READABLE else secrets.token_urlsafe(32) for k in keys}


def _readable() -> str:
    return "-".join("".join(secrets.choice(LETTERS) for _ in range(5)) for _ in range(4))


def _database_exists(settings: Settings) -> bool:
    command = ["docker", "volume", "inspect", f"{settings['COMPOSE_PROJECT_NAME']}_db"]
    return subprocess.run(command, capture_output=True).returncode == 0


def write_access_data(settings: Settings) -> None:
    """The only place where a person finds the passwords. They never appear on screen."""
    password = settings["ADMIN_PASSWORD"]
    text = f"""Zugangsdaten: {settings["APP_NAME"]}
Diese Datei liegt nur auf diesem PC. Bitte niemandem schicken.

Chat (Fragen stellen): http://localhost:{settings["PORT_CHAT"]}
  E-Mail:   steuer@localhost.local
  Passwort: {password}

Archiv (Belege ansehen und korrigieren): http://localhost:{settings["PORT_ARCHIV"]}
  Benutzer: {settings["ADMIN_USER"]}
  Passwort: {password}

Belegleser (braucht man selten): http://localhost:{settings["PORT_LESER"]}
  Benutzer: {settings["ADMIN_USER"]}
  Passwort: {password}

Kennwort der Sicherung: {settings["BACKUP_PASSPHRASE"]}
  WICHTIG: Bitte zusätzlich außerhalb dieses PCs aufschreiben.
  Ohne dieses Kennwort lässt sich eine Sicherung nicht wiederherstellen.
"""
    path = settings.data_dir / "zugangsdaten.txt"
    if not path.exists() or path.read_text("utf-8") != text:
        path.write_text(text, "utf-8")


def free_ports(settings: Settings, interactive: bool) -> Settings:
    ours = {port for _, port in doctor.published(doctor.containers())}
    changes = wizard.port_changes(settings, ours)
    for key, port in changes.items():
        print(f"Port {settings[key]} für {wizard.PORTS[key]} wird schon von einem anderen Programm benutzt.")
        if not interactive or not wizard.yes(f"Stattdessen {port} nehmen?"):
            raise RuntimeError(f"Bitte einen freien Port eintragen: uv run steuer config set {key} {port}")
    if not changes:
        return settings
    save(changes)
    settings = load()
    write_access_data(settings)
    return settings


def _compose(*args: str) -> None:
    if doctor.compose(*args).returncode:
        raise RuntimeError(
            "Docker konnte nicht alles starten, die Meldung steht darüber.\n"
            "Bitte Internetverbindung prüfen, Docker Desktop neu starten und start.cmd noch einmal ausführen."
        )


def _wait(url: str, what: str, minutes: int = 10) -> None:
    """The first start creates the databases and can take several minutes."""
    print(f"{what} startet ", end="", flush=True)
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end:
        try:
            if httpx.get(url, timeout=5, trust_env=False).status_code < 400:
                print(" bereit.")
                return
        except httpx.TransportError:
            pass  # not listening yet
        print(".", end="", flush=True)
        time.sleep(3)
    print()
    raise RuntimeError(
        f"{what} ist nach {minutes} Minuten nicht bereit. Bitte den PC neu starten und start.cmd öffnen."
    )


def _wait_until_healthy(minutes: int = 5) -> None:
    """Docker needs a moment to notice that a service is ready. What is still missing then, the check reports."""
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end and any(row["Health"] == "starting" for row in doctor.containers()):
        time.sleep(3)


def _finish(settings: Settings, result: int, interactive: bool) -> None:
    chat, archive = (f"http://localhost:{settings[key]}" for key in ("PORT_CHAT", "PORT_ARCHIV"))
    name = settings["APP_NAME"]
    print(f"\nFertig, {name} läuft." if result == 0 else "\nGestartet. Bitte die Punkte mit !! ansehen.")
    print(f"  Fragen stellen:        {chat}")
    print(f"  Belege ansehen:        {archive}")
    print(f"  Neue Belege ablegen:   {settings['INBOX_DIR']} (sie verschwinden dort, sobald sie archiviert sind)")
    print(f"  Excel-Übersichten:     {settings['REPORT_DIR']}")
    print(f"  Passwörter:            {settings.data_dir / 'zugangsdaten.txt'}")
    if settings.import_dirs:
        print("  Alte Belege kopieren:  uv run steuer import")
    if interactive:
        webbrowser.open(archive)
        webbrowser.open(chat)
