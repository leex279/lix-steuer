"""`steuer up`: from nothing, or from any interrupted state, to a running assistant. Safe to repeat."""

from __future__ import annotations

import secrets
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

import httpx

from . import doctor, hardware, startpage, wizard
from .settings import SECRET_KEYS, Settings, config_dir, load, save

# Typed by a person, so short groups without characters that look alike.
READABLE = ("ADMIN_PASSWORD", "BACKUP_PASSPHRASE")
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"
FAILURES = (httpx.HTTPError, RuntimeError, OSError)  # with PaperlessError and TimeoutError, all with a German message
BUSY = 0x102  # WAIT_TIMEOUT
STEPS = ("Einstellungen und Ordner", "Sprachmodelle", "Archiv", "Belegleser und Chat", "Prüfung")


def register(commands) -> None:
    parser = commands.add_parser("up", help="einrichten und starten, beliebig oft wiederholbar")
    parser.add_argument("--non-interactive", action="store_true", help="nichts fragen, alle Werte aus .env nehmen")
    parser.add_argument(
        "--apply", action="store_true", help="nur Archiv, Belegleser und Chat neu einrichten, etwa nach einer Immobilie"
    )
    parser.set_defaults(run=_run)


def _run(args) -> int:
    try:
        if args.apply:
            settings = load()
            if not (settings.data_dir / "leser.env").exists():
                raise RuntimeError("Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.")
            apply(settings)
            return 0
        return up(interactive=not args.non_interactive)
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen. Beim nächsten Start geht es mit dem weiter, was noch fehlt.")
    except FAILURES as e:
        print(f"\n{explain(e)}")
    return 1


def explain(error: Exception) -> str:
    if isinstance(error, httpx.HTTPError):
        return f"Ein Dienst antwortet nicht ({type(error).__name__}). Bitte start.cmd noch einmal ausführen."
    return f"Das hat nicht geklappt: {error}"


@contextmanager
def alone(settings: Settings) -> Iterator[None]:
    """Window, start page and start.cmd can each begin a start. Two at once fight over the same containers, so the
    second one waits. Windows frees the lock when a program ends, and whoever holds it may take it again."""
    import ctypes

    windows = ctypes.WinDLL("kernel32")
    windows.CreateMutexW.restype = ctypes.c_void_p
    lock = ctypes.c_void_p(windows.CreateMutexW(None, False, f"steuer-start-{settings['COMPOSE_PROJECT_NAME']}"))
    if windows.WaitForSingleObject(lock, 0) == BUSY:
        print("Gerade läuft noch ein anderer Start. Danach geht es hier weiter.", flush=True)
        while windows.WaitForSingleObject(lock, 500) == BUSY:  # in short steps, so that Ctrl+C still works
            pass
    try:
        yield
    finally:
        windows.ReleaseMutex(lock)
        windows.CloseHandle(lock)


def _step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def up(
    interactive: bool,
    step: Callable[[str], None] = _step,
    count: hardware.Count | None = None,
    agree: Callable[[str], bool] | None = None,
) -> int:
    """The desktop program follows with `step` and `count`, and `agree` answers what is left to ask."""
    settings = load()
    if settings.values.get("START_KEY"):
        # First of all, so that the page runs the program on disk, also when this start stops halfway. If its port is
        # taken, `free_ports` says so below.
        with suppress(RuntimeError, httpx.HTTPError):
            startpage.renew(settings)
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

    step(STEPS[0])
    with alone(settings):
        settings = complete(load())  # a start that was faster may have written the passwords
        wizard.prepare_dirs(settings)
        write_access_data(settings)
        settings = free_ports(settings, agree or (wizard.yes if interactive else lambda question: False))
        startpage.start(settings)
        startpage.shortcuts(settings)
        if not interactive and not settings.values.get("AUTOSTART"):
            print(f"{wizard.AUTOSTART}\nBitte den Benutzer fragen und eintragen: uv run steuer config set AUTOSTART ja")

        step(STEPS[1])
        hardware.pull(settings, count)

        settings = apply(settings, step)

    step(STEPS[4])
    result = doctor.run(settings)
    if interactive and first:
        wizard.ask_mail(settings)  # needs the running archive, and the browser must not cover the question yet
    _finish(settings, result, interactive)
    return result


def apply(settings: Settings, step: Callable[[str], None] = _step) -> Settings:
    """Make archive, reader and chat fit the settings and lists. The start page calls this after a new property."""
    with alone(settings):
        settings = load()  # a start that was faster may have changed a port
        step(STEPS[2])
        _compose("up", "-d")
        _wait(f"{settings.paperless_url}/accounts/login/", "Das Archiv")
        from . import provision

        provision.run(settings)
        settings = load()  # now with the tokens

        step(STEPS[3])
        _compose("--profile", "apps", "up", "-d", "--build")
        _wait(f"http://127.0.0.1:{settings['PORT_CHAT']}/health", "Der Chat")
        from . import chat_setup

        chat_setup.run(settings)
        _wait_until_healthy()
        return settings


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

Startseite (hier beginnen): {startpage.address_with_key(settings)}
  Die Adresse enthält den Schlüssel der Seite. Sie gilt nur auf diesem PC.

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


def free_ports(settings: Settings, agree: Callable[[str], bool]) -> Settings:
    ours = {port for _, port in doctor.published(doctor.containers())}
    if startpage.running(settings):
        ours.add(int(settings["PORT_START"]))
    changes = wizard.port_changes(settings, ours)
    for key, port in changes.items():
        print(f"Port {settings[key]} für {wizard.PORTS[key]} wird schon von einem anderen Programm benutzt.")
        if not agree(f"Stattdessen {port} nehmen?"):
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
    print(f"  Startseite:            {startpage.address(settings)} (zum ersten Öffnen: Adresse in zugangsdaten.txt)")
    print(f"  Fragen stellen:        {chat}")
    print(f"  Belege ansehen:        {archive}")
    print(f"  Neue Belege ablegen:   {settings['INBOX_DIR']} (sie verschwinden dort, sobald sie archiviert sind)")
    print(f"  Excel-Übersichten:     {settings['REPORT_DIR']}")
    print(f"  Passwörter:            {settings.data_dir / 'zugangsdaten.txt'}")
    if settings.import_dirs:
        print("  Alte Belege kopieren:  uv run steuer import")
    if interactive:
        startpage.open_page(settings)
