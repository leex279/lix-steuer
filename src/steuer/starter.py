"""What the shortcuts on the desktop and in the Startup folder start: the start page, without any window.

Runs with `pythonw.exe -I` of the Python behind .venv, so it can use the standard library only. The `pythonw.exe` in
.venv opens a console window.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]
HELP = "Die Startseite lässt sich nicht öffnen. Bitte start.cmd im Ordner des Programms doppelklicken."


def main(arguments: list[str]) -> int:
    command = [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "steuer.cli", "startseite", *arguments]
    try:
        done = subprocess.run(
            command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        code, text = done.returncode, done.stdout.strip()
    except OSError:
        code, text = 1, ""  # .venv is missing
    if code and "--open" in arguments:  # after signing in nobody has asked for the page
        # A message of the program is short and in German. Anything else says nothing to the person.
        show(HELP if not text or "Traceback" in text else text)
    return code


def show(text: str) -> None:
    import ctypes

    warning = 0x30
    ctypes.windll.user32.MessageBoxW(None, text, "Startseite", warning)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
