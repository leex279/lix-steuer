"""What the desktop program asks: `steuer programm <was>`. It decides nothing itself, the rules are in this package.

The choices of the person come as JSON on stdin, so no folder name appears in a list of processes. Every line on
stdout is one JSON object. Everything else that a command prints goes into a file that the person can open.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

from . import doctor, hardware, startpage, up, wizard
from .settings import ROOT, Settings, brand, desktop_program, load, save

Tell = Callable[..., None]
PROGRAMS = "Programme"
STEPS = [PROGRAMS, *up.STEPS]
NEEDS_REBOOT = 3  # exit code of scripts/bootstrap.ps1
NEEDED = 40e9  # bytes for programs, models and images, with some room
WISHES = 20  # folder names to try
FIXED_DRIVE = 3  # GetDriveType
PERMISSION = (
    "Windows fragt gleich, ob Änderungen erlaubt sind. Bitte mit „Ja“ bestätigen. "
    "Sehen Sie keine Frage, blinkt unten in der Taskleiste ein Symbol."
)
TERMS = "Docker Desktop zeigt beim ersten Öffnen seine Nutzungsbedingungen. Bitte dort einmal zustimmen."


def name(settings: Settings) -> str:
    """The one the person has chosen, otherwise that of the release. Older releases stored the name of their file."""
    program, chosen = desktop_program(), settings.values.get("APP_NAME")
    if not program:
        return chosen or settings["APP_NAME"]
    return chosen if chosen and chosen != program.stem else brand().get("title", program.stem)


def wording(text: str, program: str) -> str:
    """Messages name start.cmd. Whoever uses the desktop program has never seen that file."""
    text = re.sub(r"start\.cmd( danach)?( noch einmal)? (ausführen|öffnen|doppelklicken)", rf"{program}\1 \3", text)
    text = re.sub(
        rf"{re.escape(program)}( danach)? (?:ausführen|öffnen|doppelklicken)", rf"{program}\1 neu öffnen", text
    )
    return text.replace("start.cmd", program)


# state and suggestions ---------------------------------------------------------


def state(settings: Settings, choices: dict[str, Any]) -> dict[str, Any]:
    """Everything the first page shows. Changes nothing, so the program asks again after every choice."""
    problems: list[str] = []
    try:
        changes = wanted(settings, choices)
    except ValueError as e:
        problems, changes = [str(e)], wanted(settings, {})
    after = Settings(settings.values | changes)
    problems += wizard.check_dirs(after)
    profile, memory = hardware.choose(after), hardware.memory_gib(after)
    return {
        "name": name(settings),
        "state": progress(settings),
        "steps": STEPS,
        "base": _common(after),
        "backup": after["BACKUP_DIR"],
        "folders": [{"label": wizard.LABELS[key], "path": after[key]} for key in wizard.OWNED],
        "memory": round(memory),
        "model": hardware.short_name(after["READ_MODEL"]),
        "steuerllm": profile.steuerllm,
        "licensed": after.get("TAX_MODEL") == hardware.STEUERLLM,
        "notice": profile.notice,
        "programs": _programs(),
        "problems": problems,
        "hints": [*wizard.warnings(after), *_space()],
    }


def progress(settings: Settings) -> str:
    """new, started (go on without asking again), outdated (the program is newer than the setup) or ready."""
    if not (settings.data_dir / "leser.env").exists():
        return "new" if wizard.missing(settings) else "started"
    return (
        "ready"
        if _marker(settings).exists() and _marker(settings).read_text("utf-8") == version("steuer")
        else "outdated"
    )


def _marker(settings: Settings) -> Path:
    return settings.data_dir / "programm.txt"


def wanted(settings: Settings, choices: dict[str, Any]) -> dict[str, str]:
    """The choices as settings. What is not chosen keeps its value or gets a suggestion."""
    values, changes = settings.values, {}
    if not wizard.has_documents(settings):
        base = Path(wizard.clean_path(choices["base"])) if choices.get("base") else None
        open_keys = [key for key in wizard.OWNED if base or not values.get(key)]
        if open_keys:
            base = base or _free_base(settings)
            changes |= {key: str(base / wizard.SUGGESTED[key]) for key in open_keys}
    if choices.get("backup"):
        changes["BACKUP_DIR"] = wizard.clean_path(choices["backup"])
    elif not values.get("BACKUP_DIR"):
        changes["BACKUP_DIR"] = str(_backup(Path(changes.get("ARCHIVE_DIR") or values["ARCHIVE_DIR"]).parent))
    if choices.get("memory") is not None:
        changes["VRAM_GB"] = wizard.clean("VRAM_GB", str(choices["memory"]), settings)
    after = Settings(values | changes)
    profile = hardware.choose(after)
    licensed = after.get("TAX_MODEL") == hardware.STEUERLLM
    if "steuerllm" in choices or "memory" in choices or not (values.get("READ_MODEL") and values.get("TAX_MODEL")):
        changes |= hardware.model_settings(profile, choices.get("steuerllm", licensed) is True)
    # The desktop program has its own icon, so a second one is only made for somebody who has asked for it.
    changes |= {key: "" for key in wizard.EXISTING if key not in values}
    if not values.get("AUTOSTART"):
        changes["AUTOSTART"] = "nein"
    if desktop_program() and (own := name(settings)) != values.get("APP_NAME"):
        changes["APP_NAME"] = wizard.clean("APP_NAME", own, settings)
        if logo := os.environ.get("STEUER_LOGO"):
            changes["APP_LOGO"] = wizard.clean("APP_LOGO", logo, settings)
    return changes


def _common(settings: Settings) -> str:
    """The folder above the three, if they are where the suggestion puts them."""
    parents = {str(Path(settings[key]).parent) for key in wizard.OWNED}
    return parents.pop() if len(parents) == 1 else ""


def _free_base(settings: Settings) -> Path:
    """The usual folder, or the same name with a number if somebody else's files are in there."""
    program = desktop_program()  # its short name, because "-Sicherung" follows
    first = wizard.default_base().with_name(program.stem if program else name(settings))
    for n in range(1, WISHES):
        base = first if n == 1 else first.with_name(f"{first.name} {n}")
        folders = {key: str(base / wizard.SUGGESTED[key]) for key in wizard.OWNED}
        if not wizard.check_dirs(Settings({"DATA_DIR": str(settings.data_dir)} | folders)):
            return base
    return first


def _backup(base: Path) -> Path:
    """On another drive inside this PC, the one with the most space. A stick or a network drive may be gone tomorrow."""
    import ctypes

    drives = [Path(drive) for drive in os.listdrives() if drive.rstrip("\\").lower() != base.drive.lower()]
    inside = [drive for drive in drives if ctypes.windll.kernel32.GetDriveTypeW(str(drive)) == FIXED_DRIVE]
    for drive in sorted((d for d in inside if d.exists()), key=lambda d: -shutil.disk_usage(d).free):
        for number in ("", *(f" {n}" for n in range(2, WISHES))):
            folder = drive / f"{base.name}-Sicherung{number}"
            if not wizard.check_dirs(Settings({"BACKUP_DIR": str(folder)})):
                return folder
    return base / wizard.SUGGESTED["BACKUP_DIR"]


def _space() -> list[str]:
    free, drive = shutil.disk_usage(Path.home()).free, Path.home().drive
    if free >= NEEDED:
        return []
    return [
        f"Auf Laufwerk {drive} sind noch {free / 1e9:.0f} GB frei. Programme und Sprachmodelle brauchen bis zu 35 GB."
    ]


# programs of other makers ------------------------------------------------------


def _bootstrap(*switches: str) -> subprocess.CompletedProcess[str]:
    """Its sentences come back, the messages of winget go into our file."""
    script = str(ROOT / "scripts" / "bootstrap.ps1")
    command = [startpage.POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, *switches]
    return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, encoding="utf-8", errors="replace")


def _programs() -> list[dict[str, Any]]:
    done = _bootstrap("-Missing")
    if done.returncode:
        raise RuntimeError(
            "Windows PowerShell antwortet nicht. Bitte den PC neu starten und start.cmd noch einmal öffnen."
        )
    return [program for program in json.loads(done.stdout) if program["name"] != "uv"]  # it runs this command


def _start_programs(tell: Tell) -> bool:
    """Make Windows ready, install what is missing, start Docker and Ollama. False if Windows has to restart first."""
    done = _bootstrap("-Install")
    print(done.stdout, flush=True)
    if done.returncode == NEEDS_REBOOT:
        return False
    if done.returncode:
        raise RuntimeError(done.stdout.replace("\r\n", "\n").strip().rsplit("\n\n", 1)[-1].replace("\n", " "))
    return True


# commands ----------------------------------------------------------------------


def set_up(choices: dict[str, Any], tell: Tell) -> None:
    settings = load()
    try:
        changes = wanted(settings, choices)
    except ValueError as e:
        raise RuntimeError(str(e)) from None
    if problems := wizard.check_dirs(Settings(settings.values | changes)):
        raise RuntimeError("\n".join(problems))
    save(changes)  # before anything is installed, so that it goes on from here after a restart
    missing = any(not program["there"] for program in _programs())
    tell(step=PROGRAMS, note=f"{PERMISSION} {TERMS}" if missing else "")
    if not _start_programs(tell):
        tell(end="reboot")
        return
    result = up.up(
        interactive=False,
        step=lambda step: tell(step=step),
        count=lambda model, done, total: tell(model=model, done=done, total=total),
        agree=lambda question: True,  # only asks for another port
    )
    settings = load()
    _marker(settings).write_text(version("steuer"), "utf-8")
    tell(end="done", open=[line.text for line in doctor.lines(settings) if not line.ok] if result else [])


def open_page(choices: dict[str, Any], tell: Tell) -> None:
    """The page first, because it also helps when Docker does not run. Then everything that should be running."""
    settings = load()
    startpage.start(settings)
    tell(address=startpage.address_with_key(settings))
    if not _start_programs(tell):
        return
    running = {row["Service"] for row in doctor.containers() if row["State"] == "running"}
    if not running.issuperset(doctor.expected_services()):
        up.apply(settings)  # not `up`, which would restart the page that the person is looking at


def open_file(choices: dict[str, Any], tell: Tell) -> None:
    """Opens on the screen of the person. The program never reads what is in it."""
    names = {"passwords": "zugangsdaten.txt", "log": LOG}
    startpage.allow_in_front()
    os.startfile(load().data_dir / names[choices["file"]])


def reboot(choices: dict[str, Any], tell: Tell) -> None:
    """Restart Windows and open the desktop program again after signing in."""
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\RunOnce") as key:
        winreg.SetValueEx(key, "Steuer-Assistent", 0, winreg.REG_SZ, f'"{desktop_program()}"')
    subprocess.run(["shutdown", "/r", "/t", "3"], check=True)


def end(choices: dict[str, Any], tell: Tell) -> None:
    """Before the program is removed: nothing of it keeps running. Documents, passwords and the database stay."""
    settings = load()
    if not wizard.missing(settings):
        save({"AUTOSTART": "nein"})
        startpage.shortcuts(load())
        startpage.stop(settings)
        if not doctor.docker_running():  # its containers would come back with Docker
            raise RuntimeError("Docker Desktop läuft nicht.")
        doctor.compose("--profile", "apps", "down")  # without -v, which would delete the database


def _show(choices: dict[str, Any], tell: Tell) -> None:
    settings = load()
    if progress(settings) == "ready":  # every day: nothing to ask, so nothing to look up
        tell(name=name(settings), state="ready", steps=STEPS)
    else:
        tell(**state(settings, choices))


LOG = "programm.log"
COMMANDS = {
    "zustand": _show,
    "einrichten": set_up,
    "oeffnen": open_page,
    "datei": open_file,
    "neustart": reboot,
    "beenden": end,
}


def _run(args) -> int:
    choices = json.loads(sys.stdin.buffer.read() or b"{}")
    settings = load()
    program, data = desktop_program(), settings.data_dir
    with os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n", buffering=1) as channel:

        def tell(**values: Any) -> None:
            channel.write(
                wording(json.dumps(values, ensure_ascii=False), program.stem if program else name(settings)) + "\n"
            )

        # Docker and the other commands write to the same place, whoever started them.
        if args.what in ("einrichten", "oeffnen", "beenden"):
            data.mkdir(parents=True, exist_ok=True)
            log = open(data / LOG, "w", encoding="utf-8")  # noqa: SIM115 - open until the process ends
        else:
            log = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        for number in (1, 2):
            os.dup2(log.fileno(), number)
        sys.stdout.reconfigure(line_buffering=True)
        try:
            COMMANDS[args.what](choices, tell)
            return 0
        except up.FAILURES as e:
            print(up.explain(e))
            tell(end="failed", text=str(e) if isinstance(e, RuntimeError) else up.explain(e))
            return 1


def register(commands) -> None:
    parser = commands.add_parser("programm", help="für das Programm mit dem Fenster, nicht zum Eintippen")
    parser.add_argument("what", choices=COMMANDS, metavar="WAS")
    parser.set_defaults(run=_run)
