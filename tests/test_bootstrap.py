"""scripts/bootstrap.ps1 as the desktop program calls it, with a made-up winget, Docker, Ollama and Windows."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from steuer.settings import ROOT
from steuer.startpage import POWERSHELL

REBOOT = -1978334967  # winget: restart your PC to finish installation
ALWAYS, NEVER = "Winmgmt", "gibt-es-nicht"  # services of Windows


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
    """A copy of the script that looks for programs this PC cannot have and never reaches the real dism."""
    tools = tmp_path / "Werkzeuge ü"
    tools.mkdir()
    text = (ROOT / "scripts" / "bootstrap.ps1").read_text("utf-8-sig")
    changes = {"Command = 'docker'": "Command = 'probe-docker'", "Command = 'ollama'": "Command = 'probe-ollama'"}
    changes |= {"Docker Desktop.exe": "gibt es nicht.exe", "ollama app.exe": "gibt es nicht.exe"}
    changes |= {"Command = 'uv'": "Command = 'cmd'", "127.0.0.1:11434": f"127.0.0.1:{ollama}"}
    changes |= {"Start-Process dism.exe -Verb RunAs": f"Start-Process '{tools / 'dism.cmd'}'"}
    changes |= {"{ 2 } else { 10 }": "{ 0 } else { 0 }"}
    script = tmp_path / "bootstrap.ps1"

    def _run(switch, winget="", docker=True, service=ALWAYS, feature=1, dism=3010, hypervisor=True, wsl=NEVER):
        windows = {
            "Service = 'WSLService'": f"Service = '{wsl}'",
            "Get-Service vmcompute": f"Get-Service {service}",
            "Get-CimInstance Win32_OptionalFeature -Filter \"Name='VirtualMachinePlatform'\"":
                f"Write-Output ([pscustomobject]@{{ InstallState = {feature} }})",
            "(Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue)":
                f"[pscustomobject]@{{ HypervisorPresent = ${hypervisor} }}",
        }  # fmt: skip
        changed = text
        for old, new in (changes | windows).items():
            assert changed.count(old) == 1 or ".exe" in old, old
            changed = changed.replace(old, new)
        assert "dism.exe" not in changed and "RunAs" not in changed
        script.write_text(changed, "utf-8-sig")
        (tools / "docker.cmd").write_text(f"@exit /b {0 if docker else 1}\n")
        if dism is not None:  # without the file it ends like a person who does not give permission
            (tools / "dism.cmd").write_text(f'@echo %* >> "%~dp0dism.txt"\n@exit /b {dism}\n')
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
        "WSL": True, "Docker Desktop": False, "Ollama": False, "uv": True, "VM-Plattform": True,
    }, "a Docker that answers has all it needs"  # fmt: skip
    assert not (run.tools / "winget.txt").exists()


def test_a_new_pc_is_described_and_not_changed(run):
    done = run("-Missing", docker=False, service=NEVER)
    there = {p["name"]: p["there"] for p in json.loads(done.stdout)}
    assert not there["WSL"] and not there["VM-Plattform"]
    assert [p["name"] for p in json.loads(done.stdout) if p.get("windows")] == ["VM-Plattform"]
    assert not (run.tools / "dism.txt").exists() and not (run.tools / "winget.txt").exists()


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


# Windows itself ----------------------------------------------------------------


@pytest.mark.parametrize("windows", [{"service": NEVER}, {"service": ALWAYS, "feature": 2}])
def test_virtual_machines_are_turned_on_before_anything_is_installed(run, windows):
    done = run("-Install", docker=False, **windows)
    calls = (run.tools / "dism.txt").read_text().splitlines()
    assert done.returncode == 3 and "Windows muss jetzt einmal neu starten" in done.stdout
    assert len(calls) == 1 and "/featurename:VirtualMachinePlatform" in calls[0] and "/norestart" in calls[0]
    assert not (run.tools / "winget.txt").exists()


@pytest.mark.parametrize("dism", [None, 87])
def test_without_permission_it_says_how_to_go_on(run, dism):
    done = run("-Install", docker=False, service=NEVER, dism=dism)
    last = done.stdout.replace("\r\n", "\n").strip().rsplit("\n\n", 1)[-1]
    assert done.returncode == 1 and not (run.tools / "winget.txt").exists()
    assert last.startswith("Docker Desktop braucht die „VM-Plattform“ von Windows, und sie ließ sich nicht")
    assert "mit „Ja“ bestätigen" in last


def test_wsl_is_installed_first_and_windows_is_left_alone_where_it_is_ready(run):
    install = "\n".join(f'echo @exit /b 0 > "%~dp0probe-{name}.cmd"' for name in ("docker", "ollama"))
    install += '\nif "%3"=="Docker.DockerDesktop" echo @exit /b 0 > "%~dp0docker.cmd"'
    done = run("-Install", install, docker=False)
    calls = (run.tools / "winget.txt").read_text().splitlines()
    assert done.returncode == 0, done.stdout
    assert [call.split()[2] for call in calls] == ["Microsoft.WSL", "Docker.DockerDesktop", "Ollama.Ollama"]
    assert ["--silent" in call for call in calls] == [False, True, True], "a silent MSI cannot ask for admin rights"
    assert "--installer-type wix" in calls[0]
    assert not (run.tools / "dism.txt").exists()


@pytest.mark.parametrize("hypervisor, says", [(False, "weil die Virtualisierung"), (True, "ist nicht bereit")])
def test_docker_that_cannot_start_gets_the_reason(run, hypervisor, says):
    for name in ("docker", "ollama"):
        (run.tools / f"probe-{name}.cmd").write_text("@exit /b 0\n")
    done = run("-Install", docker=False, hypervisor=hypervisor, wsl=ALWAYS)
    assert done.returncode == 1 and says in done.stdout
