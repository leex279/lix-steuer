"""scripts/bootstrap.ps1 as the desktop program calls it, with a made-up winget, Docker and Ollama."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from steuer.settings import ROOT
from steuer.startpage import POWERSHELL

REBOOT = -1978334967  # winget: restart your PC to finish installation


@pytest.fixture
def ollama():
    """Answers on a port of its own, so the real Ollama does not matter."""

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_port
        server.shutdown()


@pytest.fixture
def run(tmp_path, ollama):
    """A copy of the script that looks for programs this PC cannot have."""
    tools = tmp_path / "Werkzeuge ü"
    tools.mkdir()
    text = (ROOT / "scripts" / "bootstrap.ps1").read_text("utf-8-sig")
    changes = {"Command = 'docker'": "Command = 'probe-docker'", "Command = 'ollama'": "Command = 'probe-ollama'"}
    changes |= {"Docker Desktop.exe": "gibt es nicht.exe", "ollama app.exe": "gibt es nicht.exe"}
    changes |= {"Command = 'uv'": "Command = 'cmd'", "127.0.0.1:11434": f"127.0.0.1:{ollama}"}
    for old, new in changes.items():
        assert old in text
        text = text.replace(old, new)
    script = tmp_path / "bootstrap.ps1"
    script.write_text(text, "utf-8-sig")
    (tools / "docker.cmd").write_text("@exit /b 0\n")

    def _run(switch, winget=""):
        lines = ("@echo off", 'echo %* >> "%~dp0winget.txt"', "echo Lizenztext", winget)
        (tools / "winget.cmd").write_text("\n".join(lines) + "\n")
        return subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), switch],
            env=os.environ | {"PATH": f"{tools};{os.environ['PATH']}"},
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=60,
        )  # fmt: skip

    _run.tools = tools
    return _run


def test_missing_programs_are_listed_as_json(run):
    done = run("-Missing")
    assert done.returncode == 0
    assert {p["name"]: p["there"] for p in json.loads(done.stdout)} == {
        "Docker Desktop": False, "Ollama": False, "uv": True,
    }  # fmt: skip
    assert not (run.tools / "winget.txt").exists()


def test_install_asks_nothing_and_keeps_the_text_of_winget_apart(run):
    install = "\n".join(f'echo @exit /b 0 > "%~dp0probe-{name}.cmd"' for name in ("docker", "ollama"))
    done = run("-Install", install)
    calls = (run.tools / "winget.txt").read_text().splitlines()
    assert done.returncode == 0, done.stdout
    assert [call.split()[2] for call in calls] == ["Docker.DockerDesktop", "Ollama.Ollama"]
    assert all("--accept-package-agreements" in c and "--disable-interactivity" in c for c in calls)
    assert "Lizenztext" in done.stderr and "Lizenztext" not in done.stdout


def test_refused_installation_ends_with_what_to_do(run):
    done = run("-Install", "exit /b 1")
    last = done.stdout.replace("\r\n", "\n").strip().rsplit("\n\n", 1)[-1]
    assert done.returncode == 1
    assert last.startswith("Das hat nicht geklappt: Docker Desktop, Ollama.\nBitte von Hand installieren (https://")


def test_windows_has_to_restart(run):
    done = run("-Install", f"exit /b {REBOOT}")
    assert done.returncode == 3 and "neu starten" in done.stdout
