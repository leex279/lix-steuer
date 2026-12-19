"""Checks of a running installation: one line each, OK or what to do. Never shows values from .env or file names."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import hardware, model, wizard
from .paperless import Paperless
from .settings import DEFAULTS, REQUIRED_DIRS, ROOT, SECRET_KEYS, Settings, env_path, load

INBOX_PATIENCE = 10 * 60  # seconds
BACKUP_PATIENCE = timedelta(days=3)
MIN_FREE = 10e9  # bytes


@dataclass(frozen=True)
class Line:
    ok: bool
    text: str
    check: str = ""  # set in `lines`: the start page chooses its short text and button by this name


# Docker ------------------------------------------------------------------------


def compose(*args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """Docker Compose for this installation. The .env file counts, not variables of the same name in Windows."""
    own = {*load().values, *DEFAULTS, *SECRET_KEYS, *REQUIRED_DIRS, "COMPOSE_FILE", "COMPOSE_PROFILES"}
    return subprocess.run(
        ["docker", "compose", "--env-file", str(env_path()), *args],
        cwd=ROOT,
        env={k: v for k, v in os.environ.items() if k not in own},
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def docker_running() -> bool:
    try:
        return subprocess.run(["docker", "ps", "-q"], capture_output=True, timeout=60).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def containers() -> list[dict]:
    """State of every container of this installation."""
    done = compose("ps", "-a", "--format", "json", capture=True)
    if done.returncode:
        raise RuntimeError("Docker kann die Dienste nicht anzeigen. Bitte Docker Desktop neu starten.")
    return [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]


def published(rows: list[dict]) -> list[tuple[str, int]]:
    """Address and port of everything that is reachable from outside its container."""
    return [(p["URL"], p["PublishedPort"]) for row in rows for p in row["Publishers"] or () if p["PublishedPort"]]


# checks ------------------------------------------------------------------------


def run(settings: Settings) -> int:
    """Print every check. 0 means that everything is fine."""
    ok = True
    for line in lines(settings):
        ok = ok and line.ok
        print(f"{'  OK  ' if line.ok else '  !!  '} {line.text}", flush=True)
    return 0 if ok else 1


def lines(settings: Settings) -> Iterator[Line]:
    if wizard.missing(settings) or not (settings.data_dir / "leser.env").exists():
        yield Line(False, "Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.", "einrichtung")
        return
    yield from _safely("ordner", "Die Ordner", lambda: check_folders(settings))
    yield from _safely("eingang", "Der Eingang", lambda: check_inbox(settings, time.time()))
    yield from _safely("platz", "Der freie Speicherplatz", lambda: check_space(settings))
    yield from _safely("sicherung", "Die Sicherung", lambda: check_backup(settings, datetime.now().astimezone()))
    yield from _safely("startseite", "Die Startseite", lambda: check_startpage(settings))
    try:
        yield from _named("modelle", check_models(settings, hardware.installed(settings)))
    except RuntimeError as e:
        yield Line(False, str(e), "modelle")
    if not docker_running():
        yield Line(False, "Docker Desktop läuft nicht. Bitte starten oder start.cmd ausführen.", "docker")
        return
    yield Line(True, "Docker läuft.", "docker")
    yield from _safely("dienste", "Die Dienste", lambda: check_services(expected_services(), containers()))
    yield from _safely("netz", "Die Netzwerkadressen", lambda: check_ports(containers()))
    yield from _safely("adressen", "Die KI-Adressen", lambda: check_addresses(settings, compose_config()))
    yield from _safely("ollama", "Der Weg zu Ollama", lambda: check_ollama_from_container(settings, containers()))
    yield from _safely("pruefen", "Der Stand der Belege", lambda: check_documents(settings))
    yield from _safely("durchgang", "Der letzte Durchgang", lambda: check_last_round(settings))


def _named(name: str, found: Iterable[Line]) -> list[Line]:
    return [replace(line, check=name) for line in found]


def _safely(name: str, what: str, check: Callable[[], Iterator[Line]]) -> list[Line]:
    """A check that cannot run is a finding. The details stay out, they could contain paths or addresses."""
    try:
        return _named(name, check())
    except (httpx.HTTPError, OSError, RuntimeError, KeyError) as e:
        text = f"{what}: konnte nicht geprüft werden ({type(e).__name__}). Läuft alles? Sonst start.cmd."
        return [Line(False, text, name)]


def check_folders(settings: Settings) -> Iterator[Line]:
    problems = wizard.check_dirs(settings)
    for key in (*REQUIRED_DIRS, "EXCEL_DIR"):
        if not settings.get(key):
            continue
        try:
            # Paperless ignores .tmp, so this is safe in the drop folder too.
            with tempfile.TemporaryFile(dir=settings.dir(key), suffix=".tmp"):
                pass
        except OSError:
            problems.append(f"{wizard.LABELS[key]}: Der Ordner fehlt oder lässt sich nicht beschreiben.")
    yield from (Line(False, problem) for problem in problems)
    if not problems:
        yield Line(True, "Alle Ordner sind da und beschreibbar.")


def check_inbox(settings: Settings, now: float) -> Iterator[Line]:
    left = sum(
        1
        for path in settings.dir("INBOX_DIR").rglob("*")
        if path.is_file() and path.name.lower() not in wizard.WINDOWS_FILES and now - arrived(path) > INBOX_PATIENCE
    )
    if left:
        yield Line(
            False,
            f"Im Eingang liegen {left} Dateien schon länger als 10 Minuten. Zip-Dateien, gespeicherte E-Mails "
            "und unbekannte Dateiarten werden nicht übernommen. Bitte die Belege daraus einzeln hineinlegen.",
        )
    else:
        yield Line(True, "Im Eingang ist nichts liegen geblieben.")


def arrived(path: Path) -> float:
    """A copied file keeps its old change date, but is created anew."""
    stat = path.stat()
    return max(stat.st_mtime, getattr(stat, "st_birthtime", 0))


def check_space(settings: Settings) -> Iterator[Line]:
    """The drives of the chosen folders, and the one where Docker and Ollama keep their data by default."""
    drives = {settings.dir(key).anchor for key in REQUIRED_DIRS} | {Path.home().anchor}
    low = sorted(d for d in drives if shutil.disk_usage(d).free < MIN_FREE)
    if low:
        yield Line(False, f"Auf Laufwerk {', '.join(low)} sind weniger als 10 GB frei. Bitte Platz schaffen.")
    else:
        yield Line(True, "Genug Speicherplatz ist frei.")


def check_backup(settings: Settings, now: datetime) -> Iterator[Line]:
    from . import backup

    last = backup.last_success(settings)
    since = wizard.installed_since(settings) or date.min
    if last and now - last.astimezone() <= BACKUP_PATIENCE:
        yield Line(True, f"Letzte Sicherung: {last.astimezone():%d.%m.%Y %H:%M}.")
    elif not last and now.date() - since <= BACKUP_PATIENCE:
        yield Line(True, "Die erste Sicherung läuft bald von selbst. Sofort geht es mit: uv run steuer backup")
    else:
        when = f"Die letzte Sicherung ist vom {last.astimezone():%d.%m.%Y}" if last else "Es gibt noch keine Sicherung"
        yield Line(False, f"{when}. Bitte jetzt sichern mit: uv run steuer backup")


def check_startpage(settings: Settings) -> Iterator[Line]:
    from . import startpage

    if not startpage.running(settings):
        yield Line(False, "Die Startseite läuft nicht. Bitte start.cmd ausführen.")
        return
    errors = startpage.errors(settings)
    if errors["count"]:
        types = ", ".join(sorted({e["type"] for e in errors["last"]}))
        since = datetime.fromisoformat(errors["since"])
        yield Line(
            False,
            f"Die Startseite läuft, hatte aber seit {since:%d.%m. %H:%M} Uhr {errors['count']} Fehler ({types}). "
            "Bitte start.cmd ausführen.",
        )
    else:
        yield Line(True, "Die Startseite läuft.")


def check_models(settings: Settings, present: dict[str, dict]) -> Iterator[Line]:
    if hardware.is_local(settings["OLLAMA_URL"]):
        yield Line(True, "Ollama antwortet und läuft auf diesem PC.")
    else:
        yield Line(False, "OLLAMA_URL zeigt auf einen anderen PC. Richtig ist http://host.docker.internal:11434")
    for name in hardware.needed(settings):
        entry = present.get(hardware.full_name(name))
        if hardware.is_cloud(name, entry):
            yield Line(False, f"{name} läuft in der Cloud, nicht auf diesem PC. Bitte ein anderes Modell eintragen.")
        elif entry is None:
            yield Line(False, f"{hardware.short_name(name)} ist noch nicht geladen. Bitte start.cmd ausführen.")
        else:
            yield Line(True, f"{hardware.short_name(name)} ist geladen.")


def expected_services() -> list[str]:
    done = compose("--profile", "apps", "config", "--services", capture=True)
    if done.returncode:
        raise RuntimeError("compose config")
    return sorted(done.stdout.split())


def check_services(expected: list[str], rows: list[dict]) -> Iterator[Line]:
    by_name = {row["Service"]: row for row in rows}
    down = [s for s in expected if by_name.get(s, {}).get("State") != "running"]
    weak = [s for s in expected if s not in down and by_name[s]["Health"] not in ("", "healthy")]
    if down:
        yield Line(False, f"Diese Dienste laufen nicht: {', '.join(down)}. Bitte start.cmd ausführen.")
    if weak:
        yield Line(False, f"Diese Dienste sind noch nicht bereit: {', '.join(weak)}. Bitte einige Minuten warten.")
    if not down and not weak:
        yield Line(True, f"Alle {len(expected)} Dienste laufen.")


def check_ports(rows: list[dict]) -> Iterator[Line]:
    if any(address != "127.0.0.1" for address, _ in published(rows)):
        yield Line(False, "Ein Dienst ist aus dem Netzwerk erreichbar. Bitte compose.yaml wiederherstellen.")
    else:
        yield Line(True, "Alle Dienste sind nur von diesem PC erreichbar.")


def compose_config() -> dict:
    """The final Compose settings with every password in them, so this must never be printed."""
    done = compose("--profile", "apps", "config", "--format", "json", capture=True)
    if done.returncode:
        raise RuntimeError("compose config")
    return json.loads(done.stdout)


def check_addresses(settings: Settings, config: dict) -> Iterator[Line]:
    """Every web address a service gets must be another service, this PC, or the one Ollama."""
    allowed = {*config["services"], "localhost", "127.0.0.1"}
    ollama = settings["OLLAMA_URL"].rstrip("/")
    foreign = sorted(
        {
            f"{name}: {key}"
            for name, service in config["services"].items()
            for key, value in (service.get("environment") or {}).items()
            if str(value).startswith(("http://", "https://"))
            and str(value).rstrip("/") != ollama
            and urlsplit(str(value)).hostname not in allowed
        }
    )
    if foreign:
        yield Line(False, f"Fremde Adresse eingestellt bei {', '.join(foreign)}. Belege könnten diesen PC verlassen.")
    else:
        yield Line(True, "Die einzige KI-Adresse ist das Ollama auf diesem PC.")


def check_ollama_from_container(settings: Settings, rows: list[dict]) -> Iterator[Line]:
    if not any(row["Service"] == "chat" and row["State"] == "running" for row in rows):
        return  # already reported by check_services
    code = "import sys, urllib.request; urllib.request.urlopen(sys.argv[1] + '/api/version', timeout=15)"
    if compose("exec", "-T", "chat", "python", "-c", code, settings["OLLAMA_URL"], capture=True).returncode:
        yield Line(False, "Die Dienste erreichen Ollama nicht. Bitte Ollama beenden, neu starten und erneut prüfen.")
    else:
        yield Line(True, "Die Dienste erreichen Ollama.")


def check_documents(settings: Settings) -> Iterator[Line]:
    paperless = Paperless(settings.paperless_url, settings["WORKER_TOKEN"], timeout=30)
    waiting = paperless.get("documents/", tags__name__iexact=model.TAG_READ, page_size=1)["count"]
    status = paperless.fields[model.STATUS]
    option = next(o["id"] for o in status["extra_data"]["select_options"] if o["label"] == model.PRUEFEN)
    query = json.dumps([status["id"], "exact", option])
    doubtful = paperless.get("documents/", custom_field_query=query, page_size=1)["count"]
    yield Line(True, f"Belege, die noch gelesen werden: {waiting}. Belege zum Nachsehen („prüfen“): {doubtful}.")
    if not paperless.get("documents/", page_size=1)["count"] and _backup_has_documents(settings):
        command = f'uv run steuer restore "{settings.dir("BACKUP_DIR")}"'
        yield Line(False, f"Das Archiv ist leer, die Sicherung nicht. Zurückholen mit: {command}")


def check_last_round(settings: Settings) -> Iterator[Line]:
    from . import worker

    if failed := worker.failed_steps(settings):
        yield Line(
            False,
            f"Beim letzten Durchgang hat nicht alles geklappt: {', '.join(failed)}. Bitte start.cmd ausführen. "
            "Steht diese Zeile danach wieder hier, bitte weitergeben.",
        )
    else:
        yield Line(True, "Der letzte Durchgang hat geklappt.")


def _backup_has_documents(settings: Settings) -> bool:
    """After the data in Docker was lost, the folder still holds the backup of the old archive."""
    from . import backup

    marker = settings.dir("BACKUP_DIR") / backup.SUCCESS
    if not marker.exists():
        return False
    originals = backup.read_success(marker)[2] / "archiv" / "originals"
    return any(path.is_file() for path in originals.rglob("*"))


# command -----------------------------------------------------------------------


def register(commands) -> None:
    parser = commands.add_parser("doctor", help="prüfen, ob alles läuft")
    parser.set_defaults(run=lambda args: run(load()))
