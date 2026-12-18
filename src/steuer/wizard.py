"""Questions of the first start, the rules for folders, and changing single settings."""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from datetime import date
from itertools import combinations
from pathlib import Path

import httpx

from . import hardware
from .settings import DEFAULTS, REQUIRED_DIRS, SECRET_KEYS, Settings, load, save

LABELS = {
    "ARCHIVE_DIR": "Archiv",
    "INBOX_DIR": "Eingang",
    "REPORT_DIR": "Ordner für die Excel-Übersichten",
    "BACKUP_DIR": "Ordner für die Sicherung",
    "EXCEL_DIR": "Ordner mit Ihren Excel-Listen",
    "IMPORT_DIRS": "Ordner mit vorhandenen Belegen",
    "DATA_DIR": "Ordner mit den Programmdaten",
}
SUGGESTED = {
    "ARCHIVE_DIR": "Archiv",
    "INBOX_DIR": "Eingang",
    "REPORT_DIR": "Excel-Übersichten",
    "BACKUP_DIR": "Sicherung",
}  # below one folder of their own
OWNED = ("ARCHIVE_DIR", "INBOX_DIR", "REPORT_DIR")  # this program writes or removes files there
EXISTING = ("EXCEL_DIR", "IMPORT_DIRS")  # belong to the user and are never created here
PORTS = {
    "PORT_START": "die Startseite",
    "PORT_ARCHIV": "das Archiv",
    "PORT_LESER": "den Belegleser",
    "PORT_CHAT": "den Chat",
}
# Everything `config set` may change. .env.example documents the same names.
NAMES = frozenset(DEFAULTS) | frozenset(REQUIRED_DIRS) | {"VRAM_GB", "LESER_INTERVAL", "WORKER_SECONDS"}
WINDOWS_FILES = ("desktop.ini", "thumbs.db")  # hidden files in folders that look empty
AUTOSTART = "Soll die Startseite auf dem Desktop liegen und nach dem Anmelden von selbst bereitstehen?"
CLOUD_FOLDERS = ("onedrive", "dropbox", "google drive", "nextcloud", "icloud")


# rules for folders -------------------------------------------------------------


def clean_path(text: str) -> str:
    """A path as typed, pasted with quotes or dragged into the window.

    Path() also drops a trailing backslash, which Compose would read as an escaped quote in .env.
    """
    path = Path(text.strip().strip('"').strip())
    if not path.is_absolute():
        raise ValueError("Bitte den ganzen Pfad angeben, zum Beispiel D:\\Steuer\\Archiv.")
    if re.search(r"[';<>|?*\"]", str(path)):
        raise ValueError("Der Ordnername darf diese Zeichen nicht enthalten: ' ; < > | ? * \"")
    return str(path)


def check_dirs(settings: Settings) -> list[str]:
    """Problems with the folder settings in plain German. Changes nothing."""
    folders = _folders(settings)
    personal = _personal_folders()
    problems = []
    for key, path in folders:
        try:
            problem = _problem(settings, key, path, personal)
        except OSError:
            problem = "kann nicht gelesen werden. Bitte einen anderen Ordner wählen."
        if problem:
            problems.append(f"{LABELS[key]}: Der Ordner {problem}")
    for (key, path), (other_key, other) in combinations(folders, 2):
        if {key, other_key} == set(EXISTING):
            continue  # both belong to the user, and the import leaves the Excel folder out
        if path == other:
            problems.append(f"{LABELS[key]} und {LABELS[other_key]}: Das ist derselbe Ordner. Bitte zwei nehmen.")
        elif path.is_relative_to(other) or other.is_relative_to(path):
            problems.append(
                f"{LABELS[key]} und {LABELS[other_key]}: Ein Ordner liegt im anderen. Bitte getrennte Ordner nehmen."
            )
    return problems


def _folders(settings: Settings) -> list[tuple[str, Path]]:
    """Resolved, so links and different spellings of the same folder are noticed. Windows paths ignore case."""
    keys = [k for k in (*REQUIRED_DIRS, "EXCEL_DIR", "DATA_DIR") if settings.get(k)]
    return [(k, settings.dir(k).resolve()) for k in keys] + [("IMPORT_DIRS", p.resolve()) for p in settings.import_dirs]


def _problem(settings: Settings, key: str, path: Path, personal: list[Path]) -> str:
    if key != "IMPORT_DIRS" and str(path).startswith("\\\\"):
        return "liegt im Netzwerk, darauf kann Docker nicht zugreifen. Bitte eine Festplatte an diesem PC nehmen."
    if not Path(path.anchor).exists():
        return f"liegt auf Laufwerk {path.drive}, das gerade nicht da ist. Bitte anschließen oder ein anderes nehmen."
    if path == Path(path.anchor) or any(p.is_relative_to(path) for p in personal):
        return "ist ein ganzes Laufwerk oder ein Hauptordner von Windows. Bitte einen eigenen Unterordner nehmen."
    if path.exists() and not path.is_dir():
        return "ist eine Datei. Bitte einen Ordner angeben."
    if key in EXISTING and not path.is_dir():
        return "ist nicht vorhanden. Bitte den Pfad prüfen."
    if key in OWNED and not _is_empty(path) and Path(_owned(settings).get(key, "")) != path:
        reason = {
            "INBOX_DIR": "Aus dem Eingang werden Dateien nach dem Archivieren entfernt.",
            "ARCHIVE_DIR": "Das Archiv ordnet Dateien selbst um.",
            "REPORT_DIR": "Die Übersichten dort werden immer wieder neu geschrieben.",
        }[key]
        return f"enthält schon Dateien. {reason} Bitte einen neuen oder leeren Ordner nehmen."
    if key == "BACKUP_DIR":
        from . import backup

        if not _is_empty(path) and not (path / backup.MARKER).exists():
            return "enthält schon andere Dateien. Bitte einen neuen oder leeren Ordner nehmen."
    return ""


def warnings(settings: Settings) -> list[str]:
    """Allowed, but the user should know."""
    folders = dict(_folders(settings))
    result = []
    if {"ARCHIVE_DIR", "BACKUP_DIR"} <= folders.keys() and folders["ARCHIVE_DIR"].drive == folders["BACKUP_DIR"].drive:
        result.append(
            "Sicherung und Archiv liegen auf demselben Laufwerk. Geht es kaputt, ist beides weg. "
            "Besser ist eine andere oder externe Festplatte."
        )
    result += [
        f"{LABELS[key]}: Dieser Ordner wird mit dem Internet abgeglichen. Ihre Belege verlassen dann diesen PC."
        for key, path in folders.items()
        if _in_cloud(path)
    ]
    return result


def _in_cloud(path: Path) -> bool:
    return any(part.lower().startswith(CLOUD_FOLDERS) for part in path.parts)


def _is_empty(path: Path) -> bool:
    return not path.exists() or all(x.name.lower() in WINDOWS_FILES for x in path.iterdir())


def _personal_folders() -> list[Path]:
    """Documents, Desktop and Downloads, also when they were moved to another place."""
    import winreg  # exists on Windows only, and the worker container imports this module too

    path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    names = {"Personal": "Documents", "Desktop": "Desktop", "{374DE290-123F-4565-9164-39C4925E467B}": "Downloads"}
    result = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
        for name, usual in names.items():
            try:
                folder = os.path.expandvars(winreg.QueryValueEx(key, name)[0])
            except OSError:
                folder = str(Path.home() / usual)  # never moved, so Windows has no entry
            result.append(Path(folder).resolve())
    return result


# The marker lies outside the folders: a file in the drop folder would itself be archived.


def _marker(settings: Settings) -> Path:
    return settings.data_dir / "ordner.json"


def _owned(settings: Settings) -> dict[str, str]:
    marker = _marker(settings)
    return json.loads(marker.read_text("utf-8")) if marker.exists() else {}


def installed_since(settings: Settings) -> date | None:
    since = _owned(settings).get("seit")
    return date.fromisoformat(since) if since else None


def prepare_dirs(settings: Settings) -> None:
    """Create the folders and remember them as ours. Only call it when `check_dirs` found no problem."""
    from . import backup

    backup.prepare_dir(settings)  # refuses foreign files, so it comes first
    # Docker would create missing folders itself, owned by its administrator.
    for folder in (*(settings.dir(key) for key in OWNED), settings.data_dir / "worker"):
        folder.mkdir(parents=True, exist_ok=True)
    owned = {"seit": date.today().isoformat()} | _owned(settings)
    owned |= {key: str(settings.dir(key).resolve()) for key in OWNED}
    _marker(settings).write_text(json.dumps(owned, ensure_ascii=False, indent=1), "utf-8")


def has_documents(settings: Settings) -> bool:
    archive = _owned(settings).get("ARCHIVE_DIR")
    return bool(archive) and any(p.is_file() for p in Path(archive, "documents", "originals").rglob("*"))


# ports -------------------------------------------------------------------------


def port_in_use(port: int) -> bool:
    """Both tests are needed: a program listening on all addresses does not block the bind on 127.0.0.1."""
    with socket.socket() as probe:
        probe.settimeout(0.3)  # Windows tries a closed port for two seconds
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return True
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def port_changes(settings: Settings, ours: set[int]) -> dict[str, str]:
    """A free port for every one that another program uses. `ours` are the ports of the running assistant."""
    taken = {int(settings[key]) for key in PORTS}
    changes = {}
    for key in PORTS:
        port = int(settings[key])
        if port in ours or not port_in_use(port):
            continue
        free = next(p for p in range(port + 1, 65536) if p not in taken and not port_in_use(p))
        taken.add(free)
        changes[key] = str(free)
    return changes


# questions ---------------------------------------------------------------------


def yes(question: str, default: bool = True) -> bool:
    while True:
        answer = input(f"{question} [{'J/n' if default else 'j/N'}] ").strip().lower()
        if not answer:
            return default
        if answer in ("j", "ja", "y", "yes"):
            return True
        if answer in ("n", "nein", "no"):
            return False
        print("Bitte j für Ja oder n für Nein eingeben.")


def need_window() -> None:
    """Stop before the first question when nobody can answer. isatty() would also accept the empty device NUL."""
    import ctypes
    import msvcrt

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    if not ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_ulong())):
        raise RuntimeError(
            "Hier sind Fragen zu beantworten, aber dieses Fenster nimmt keine Eingaben an.\n"
            "Bitte start.cmd doppelklicken, oder alle Werte eintragen und `uv run steuer up --non-interactive` starten."
        )


def missing(settings: Settings) -> list[str]:
    """Values that have no default and that only the user knows."""
    return [key for key in REQUIRED_DIRS if not settings.values.get(key)]


def open_questions(settings: Settings) -> bool:
    return bool(
        missing(settings)
        or any(key not in settings.values for key in EXISTING)
        or not all(settings.values.get(key) for key in ("READ_MODEL", "TAX_MODEL", "AUTOSTART"))
    )


def ask(settings: Settings) -> dict[str, str]:
    """Ask for everything .env does not answer yet and return the new values."""
    if not open_questions(settings):
        return {}
    print(
        "\nWillkommen! Ein paar Fragen, dann läuft alles von selbst.\n"
        "Mit der Eingabetaste nehmen Sie den Vorschlag in Klammern.\n"
        "Einen Ordner können Sie auch mit der Maus in dieses Fenster ziehen.\n"
    )
    changes: dict[str, str] = {}
    base = default_base()
    folders = (
        ("ARCHIVE_DIR", "Hier liegen später alle Belege, geordnet nach Jahr und Kategorie."),
        (
            "INBOX_DIR",
            "Legen Sie neue Belege einfach hier hinein. Sie werden archiviert und verschwinden dann aus dem Ordner.\n"
            "Bitte einen neuen, leeren Ordner nehmen, nicht Ihre vorhandene Ablage.",
        ),
        ("REPORT_DIR", "Hier entsteht für jedes Steuerjahr eine Excel-Übersicht."),
        ("BACKUP_DIR", "Jeden Tag wird alles gesichert. " + _other_drives(base)),
    )
    for key, text in folders:
        if not settings.values.get(key):
            changes[key] = _ask_folder(settings, changes, key, text, str(base / SUGGESTED[key]))
    if "EXCEL_DIR" not in settings.values:
        text = "Führen Sie eigene Excel-Listen, die durchsuchbar sein oder ergänzt werden sollen? Sonst leer lassen."
        changes["EXCEL_DIR"] = _ask_folder(settings, changes, "EXCEL_DIR", text, "")
    if "IMPORT_DIRS" not in settings.values:
        changes["IMPORT_DIRS"] = _ask_import_dirs(settings, changes)
    if not all(settings.values.get(key) for key in ("READ_MODEL", "TAX_MODEL")):
        changes |= _ask_models(settings)
    return changes | ask_autostart(settings)


def default_base() -> Path:
    """Documents, unless Windows keeps that folder in OneDrive."""
    documents = _personal_folders()[0]
    return (Path.home() if _in_cloud(documents) else documents) / "Steuer-Assistent"


def _other_drives(base: Path) -> str:
    others = [d for d in os.listdrives() if d.rstrip("\\").lower() != base.drive.lower() and Path(d).exists()]
    if not others:
        return "Am sichersten ist eine externe Festplatte."
    return f"Am sichersten ist eine andere Festplatte, zum Beispiel {others[0]}Steuer-Sicherung."


def _ask_folder(settings: Settings, changes: dict[str, str], key: str, text: str, default: str) -> str:
    """Ask until the folder fits to all others. An optional folder may stay empty."""
    print(f"\n{LABELS[key]}\n{text}")
    while True:
        typed = input(f"Ordner [{default or 'keiner'}]: ").strip() or default
        if not typed:
            return ""
        try:
            value = clean_path(typed)
        except ValueError as e:
            print(e)
            continue
        before = Settings(settings.values | changes)
        # Several import folders are possible, so the new one is checked against the earlier ones too.
        after = Settings(before.values | {key: f"{before.get(key)};{value}" if key == "IMPORT_DIRS" else value})
        if problems := [p for p in check_dirs(after) if p not in check_dirs(before)]:
            print("\n".join(problems))
            continue
        hints = [w for w in warnings(after) if w not in warnings(before)]
        if not hints:
            return value
        print("\n".join(hints))
        if yes("Trotzdem diesen Ordner nehmen?", default=False):
            return value


def _ask_import_dirs(settings: Settings, changes: dict[str, str]) -> str:
    text = (
        "Haben Sie schon Ordner mit Belegen, die später ins Archiv kopiert werden sollen?\n"
        "Dort wird nichts verändert oder gelöscht. Sonst leer lassen."
    )
    folders: list[str] = []
    while True:
        found = _ask_folder(settings, changes | {"IMPORT_DIRS": ";".join(folders)}, "IMPORT_DIRS", text, "")
        if not found:
            return ";".join(folders)
        folders.append(found)
        text = "Noch einen? Sonst leer lassen."


def _ask_models(settings: Settings) -> dict[str, str]:
    """The graphics card decides about the models; the user can correct what was found."""
    changes: dict[str, str] = {}
    memory = hardware.memory_gib(settings)
    print("\nGrafikkarte")
    found = f"Gefunden: {memory:.0f} GB Grafikspeicher." if memory else "Es wurde keine Grafikkarte gefunden."
    if not yes(f"{found} Stimmt das?"):
        while True:
            try:
                changes["VRAM_GB"] = clean("VRAM_GB", input("Wie viele GB Grafikspeicher hat die Karte? "), settings)
                break
            except ValueError as e:
                print(e)
    profile = hardware.choose(Settings(settings.values | changes))
    print(f"Profil: {profile.label}, Belege liest {profile.read_model}.")
    if profile.notice:
        print(profile.notice)
    chosen = hardware.model_settings(profile, profile.steuerllm and _ask_licence())
    # Values somebody already chose stay as they are.
    return changes | {k: v for k, v in chosen.items() if not settings.values.get(k)}


def _ask_licence() -> bool:
    print(
        "\nSteuerLLM\n"
        "Dieses Sprachmodell kennt das deutsche Steuerrecht und beantwortet im Chat Steuerfragen.\n"
        "Die Lizenz (CC BY-NC 4.0, dazu „Research and academic use only“) erlaubt es nur für Forschung und Lehre\n"
        "und nicht für gewerbliche Zwecke. Nachlesen: https://huggingface.co/windprak/open_steuerllm\n"
        "Ohne Ihre Zustimmung beantwortet das Modell Qwen die Steuerfragen. Alles andere bleibt gleich."
    )
    return yes("Ich halte mich an diese Lizenz und möchte SteuerLLM benutzen.", default=False)


def ask_autostart(settings: Settings) -> dict[str, str]:
    """Once. The answer can be changed with `config set AUTOSTART`."""
    if settings.values.get("AUTOSTART"):
        return {}
    print("\nStartseite\nDort sehen Sie Ihre Zahlen und was noch zu tun ist. Sie läuft im Hintergrund auf diesem PC.")
    return {"AUTOSTART": "ja" if yes(AUTOSTART) else "nein"}


def ask_properties(settings: Settings) -> None:
    if yes("\nHaben Sie vermietete Immobilien?"):
        from . import properties

        properties.ask_all(settings)


def ask_mail(settings: Settings) -> None:
    """Needs the running archive, because the login is stored there and nowhere else."""
    print("\nE-Mail\nRechnungen aus Ihrem Postfach können von selbst ins Archiv kommen. Gelöscht wird dort nichts.")
    if yes("Jetzt ein Postfach anschließen?"):
        from . import mail

        mail.add(settings)


# commands ----------------------------------------------------------------------


def clean(name: str, value: str, settings: Settings) -> str:
    """The value as it is stored, or a ValueError that says what is wrong."""
    value = value.strip()
    if "\n" in value or "'" in value:
        raise ValueError("Das Zeichen ' und Zeilenumbrüche sind nicht erlaubt.")
    if name == "IMPORT_DIRS":
        return ";".join(clean_path(part) for part in value.split(";") if part.strip())
    if name in LABELS:
        return "" if name == "EXCEL_DIR" and not value else clean_path(value)
    if name == "APP_LOGO" and value:
        path = clean_path(value)
        if Path(path).suffix.lower() not in (".png", ".jpg", ".gif", ".svg") or not Path(path).is_file():
            raise ValueError("Bitte eine vorhandene Bilddatei angeben: PNG, JPG, GIF oder SVG.")
        return path
    if name == "APP_NAME" and not 1 <= len(value) <= 48:
        raise ValueError("Bitte einen Namen mit höchstens 48 Zeichen nehmen.")
    if name.startswith("PORT_"):
        others = {settings[key] for key in PORTS if key != name}
        if not value.isdigit() or not 1024 <= int(value) <= 65535 or value in others:
            raise ValueError("Bitte eine Zahl zwischen 1024 und 65535 nehmen, die kein anderer Teil benutzt.")
    elif name == "OLLAMA_URL" and not hardware.is_local(value):
        raise ValueError("Nur das Ollama auf diesem PC ist erlaubt: http://host.docker.internal:11434")
    elif name in ("READ_MODEL", "TAX_MODEL"):
        if not value or hardware.is_cloud(value):
            raise ValueError("Bitte ein Modell nehmen, das auf diesem PC läuft. Cloud-Modelle sind nicht erlaubt.")
        if value == hardware.STEUERLLM and settings.get("TAX_MODEL") != value:
            raise ValueError("SteuerLLM braucht Ihre Zustimmung zur Lizenz: uv run steuer privat")
    elif name in ("VRAM_GB", "TAX_CONTEXT", "WORKER_SECONDS") and not re.fullmatch(r"\d{1,6}", value):
        raise ValueError("Bitte eine ganze Zahl angeben, zum Beispiel 16.")
    elif name == "LESER_INTERVAL" and len(value.split()) != 5:
        raise ValueError('Bitte in dieser Form angeben: "*/5 * * * *" (alle fünf Minuten).')
    elif name == "COMPOSE_PROJECT_NAME" and not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
        raise ValueError("Bitte nur Kleinbuchstaben, Ziffern und Bindestriche nehmen.")
    elif name == "AUTOSTART" and value.lower() not in ("ja", "nein", ""):
        raise ValueError("Bitte ja oder nein angeben.")
    elif name == "ADMIN_USER" and not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("Bitte nur Buchstaben, Ziffern, Punkt und Bindestrich nehmen.")
    return value.lower() if name == "AUTOSTART" else value


def _config_set(args) -> int:
    settings, name = load(), args.name.upper()
    if name in SECRET_KEYS:
        print(f"{name} ist geheim und wird nicht über die Befehlszeile geändert. start.cmd erzeugt es selbst.")
        return 1
    if name not in NAMES:
        print(f"{args.name} gibt es nicht. Möglich sind: {', '.join(sorted(NAMES))}")
        return 1
    if name in ("ARCHIVE_DIR", "DATA_DIR", "COMPOSE_PROJECT_NAME", "ADMIN_USER") and has_documents(settings):
        print(f"{name} lässt sich nicht mehr ändern, weil schon Belege im Archiv liegen.")
        return 1
    try:
        changes = {name: clean(name, args.value, settings)}
    except ValueError as e:
        print(f"{name}: {e}")
        return 1
    if name == "VRAM_GB":
        licensed = settings.get("TAX_MODEL") == hardware.STEUERLLM
        changes |= hardware.model_settings(hardware.choose(Settings(changes)), licensed)
    after = Settings(settings.values | changes)
    if name in LABELS:
        before = check_dirs(settings)
        if problems := [p for p in check_dirs(after) if p not in before]:
            print("\n".join(problems))
            return 1
        for warning in warnings(after):
            print(f"Hinweis: {warning}")
    save(changes)
    print(f"{name} ist gespeichert und gilt nach dem nächsten Start mit start.cmd.")
    return 0


def _private(args) -> int:
    """Everything that only the user may enter, so that somebody else can do the rest of the setup."""
    need_window()
    settings = load()
    profile = hardware.choose(settings)
    if profile.steuerllm:
        chosen = hardware.model_settings(profile, _ask_licence())
        if settings.values.get("READ_MODEL"):
            del chosen["READ_MODEL"]  # chosen earlier, only the licence is asked again
        save(chosen)
        settings = load()
    else:
        print(profile.notice)
    ask_properties(settings)
    save(ask_autostart(settings))
    try:
        httpx.get(settings.paperless_url, timeout=5, trust_env=False)
    except httpx.TransportError:
        print("\nFür das Postfach muss der Assistent laufen. Bitte start.cmd ausführen und danach noch einmal hierher.")
        return 0
    ask_mail(settings)
    print("\nGespeichert. Die Änderungen gelten nach dem nächsten Start mit start.cmd.")
    return 0


def register(commands) -> None:
    config = commands.add_parser("config", help="eine Einstellung ändern").add_subparsers(
        dest="config", required=True, metavar="BEFEHL"
    )
    setter = config.add_parser("set", help='zum Beispiel: steuer config set BACKUP_DIR "E:\\Sicherung"')
    setter.add_argument("name", metavar="NAME")
    setter.add_argument("value", metavar="WERT")
    setter.set_defaults(run=_config_set)
    private = commands.add_parser("privat", help="Lizenz, Immobilien und Postfach selbst eintragen")
    private.set_defaults(run=_private)
