"""Graphics memory decides which models run. All model traffic goes to the Ollama on this PC."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .settings import Settings, load

STEUERLLM = "hf.co/User954738/open_steuerllm-Q4_K_M-GGUF:Q4_K_M"
STEUERLLM_SHA256 = "aceb20fc76b7e3f1b5bfa06e886a14082d128f592addfd23c276a4a23c416f34"
GIB = 1024**3
Count = Callable[[str, int, int], None]  # model, bytes that are here, bytes in total


@dataclass(frozen=True)
class Profile:
    label: str
    read_model: str
    steuerllm: bool
    tax_context: int
    notice: str = ""


LARGE = Profile("große Grafikkarte", "qwen3.5:9b", True, 8192)
MEDIUM = Profile(
    "mittlere Grafikkarte",
    "qwen3.5:9b",
    True,
    4096,
    "SteuerLLM passt nicht ganz auf diese Grafikkarte und rechnet zum Teil auf dem Prozessor.\n"
    "Eine Antwort auf eine Steuerfrage kann ein bis zwei Minuten dauern. Belege lesen geht normal schnell.",
)
SMALL = Profile(
    "kleine Grafikkarte",
    "qwen3.5:4b",
    False,
    4096,
    "SteuerLLM ist für diese Grafikkarte zu groß. Steuerfragen beantwortet das kleinere Modell Qwen.",
)


def for_memory(gib: float) -> Profile:
    """The limits leave room because a "16 GB" card reports 15.9 GiB and a "24 GB" card 23.9."""
    if gib >= 22:
        return LARGE
    return MEDIUM if gib >= 14 else SMALL


def choose(settings: Settings) -> Profile:
    return for_memory(memory_gib(settings))


def model_settings(profile: Profile, licensed: bool) -> dict[str, str]:
    """The .env values of a profile. Without the confirmed licence Qwen answers tax questions too."""
    return {
        "READ_MODEL": profile.read_model,
        "TAX_MODEL": STEUERLLM if licensed and profile.steuerllm else profile.read_model,
        "TAX_CONTEXT": str(profile.tax_context),
    }


# graphics memory --------------------------------------------------------------


def memory_gib(settings: Settings) -> float:
    """VRAM_GB from .env wins. 0 means that no graphics card was found."""
    own = settings.get("VRAM_GB")
    if own:
        try:
            return float(own.replace(",", "."))
        except ValueError:
            raise RuntimeError("VRAM_GB in den Einstellungen muss eine Zahl sein, zum Beispiel 16.") from None
    return parse_nvidia_smi(_nvidia_smi()) or largest(_registry_values())


def _nvidia_smi() -> str:
    command = ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""  # no NVIDIA card, the registry knows every card
    return done.stdout if done.returncode == 0 else ""


def parse_nvidia_smi(text: str) -> float:
    """One line per card in MiB; cards without own memory report [N/A]."""
    return max((int(line) / 1024 for line in text.split("\n") if line.strip().isdigit()), default=0)


def _registry_values() -> list[int | bytes]:
    import winreg  # exists on Windows only, and the worker container imports this module too

    path = r"SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    values: list[int | bytes] = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            name = winreg.EnumKey(root, i)
            if not name.startswith("0"):
                continue  # "Properties" and "Configuration" are closed to normal users
            try:
                with winreg.OpenKey(root, name) as card:
                    values.append(winreg.QueryValueEx(card, "HardwareInformation.qwMemorySize")[0])
            except OSError:
                continue  # remote desktop and virtual adapters have no memory entry
    return values


def largest(values: Iterable[int | bytes]) -> float:
    """The graphics chip inside the processor is listed as well, so the largest card counts."""
    numbers = [int.from_bytes(v, "little") if isinstance(v, bytes) else v for v in values]
    return max(numbers, default=0) / GIB


# models -----------------------------------------------------------------------


def _client(settings: Settings, timeout: float = 15) -> httpx.Client:
    # trust_env=False: a system-wide proxy must never see what goes to the local models.
    return httpx.Client(base_url=settings.ollama_host_url, timeout=timeout, trust_env=False)


def full_name(model: str) -> str:
    return model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"


def short_name(model: str) -> str:
    return "SteuerLLM" if model == STEUERLLM else model


def is_local(url: str) -> bool:
    """The services run in Docker and reach the Ollama of this PC under this one name."""
    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname == "host.docker.internal"


def is_cloud(model: str, entry: dict | None = None) -> bool:
    """Ollama's cloud models run on other computers. A copy under a harmless name still has `remote_host`."""
    return bool(re.search(r"[:-]cloud(:|$)", model, re.IGNORECASE) or (entry or {}).get("remote_host"))


def installed(settings: Settings) -> dict[str, dict]:
    try:
        with _client(settings) as ollama:
            return {m["name"]: m for m in ollama.get("/api/tags").raise_for_status().json()["models"]}
    except httpx.HTTPError:
        raise RuntimeError("Ollama antwortet nicht. Bitte Ollama starten und noch einmal versuchen.") from None


def needed(settings: Settings) -> list[str]:
    return list(dict.fromkeys(m for m in (settings.get("READ_MODEL"), settings.get("TAX_MODEL")) if m))


def pull(settings: Settings, count: Count | None = None) -> None:
    """Download what is missing. Models that are already there need no internet. `count` follows the progress."""
    for model in needed(settings):
        present = installed(settings)
        if is_cloud(model, present.get(full_name(model))):
            raise RuntimeError(
                f"{model} läuft nicht auf diesem PC, sondern in der Cloud. Bitte ein anderes Modell eintragen."
            )
        if full_name(model) not in present:
            _download(settings, model, count)
        if model == STEUERLLM:
            _verify_steuerllm(settings)


def _download(settings: Settings, model: str, count: Count | None) -> None:
    print(f"  {short_name(model)} wird geladen. Das kann lange dauern, das Fenster bitte offen lassen.")
    sizes: dict[str, tuple[int, int]] = {}
    status, error, shown = "", "", -1
    try:
        # Checking a finished 17 GB file takes minutes without any message, hence the long timeout.
        with _client(settings, 900) as ollama, ollama.stream("POST", "/api/pull", json={"model": model}) as response:
            for line in response.iter_lines():
                event = json.loads(line)
                status, error = event.get("status", ""), event.get("error", "")
                if event.get("total"):
                    sizes[event["digest"]] = event.get("completed", 0), event["total"]
                    shown = _progress(model, sizes, shown)
                    if count:
                        count(short_name(model), *_sum(sizes))
    except httpx.TransportError:
        status = "interrupted"
    if sys.stdout.isatty() and sizes:
        print()
    if error or status != "success":
        raise RuntimeError(
            f"{short_name(model)} konnte nicht geladen werden. Ollama meldet: {error or 'Verbindung beendet'}.\n"
            "Bitte Internet und freien Speicherplatz prüfen und noch einmal starten. "
            "Der Download macht dort weiter, wo er aufgehört hat."
        )


def _progress(model: str, sizes: dict[str, tuple[int, int]], shown: int) -> int:
    """One line that counts up on screen; in a log file one line for every 10 percent."""
    done, total = _sum(sizes)
    percent = done * 100 // total
    live = sys.stdout.isatty()
    step = percent if live else percent // 10
    if step != shown:
        line = f"  {short_name(model)}: {_number(done / 1e9)} von {_number(total / 1e9)} GB geladen ({percent} %)"
        print(f"\r{line}   " if live else line, end="" if live else "\n", flush=True)
    return step


def _sum(sizes: dict[str, tuple[int, int]]) -> tuple[int, int]:
    """Bytes that are here and bytes in total. A model comes in several files."""
    return sum(done for done, _ in sizes.values()), sum(total for _, total in sizes.values())


def _number(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def _verify_steuerllm(settings: Settings) -> None:
    with _client(settings) as ollama:
        answer = ollama.post("/api/show", json={"model": STEUERLLM}).raise_for_status().json()
    if model_digest(answer["modelfile"]) != STEUERLLM_SHA256:
        raise RuntimeError(
            "Die geladene Datei von SteuerLLM ist nicht die geprüfte Fassung und wird deshalb nicht benutzt.\n"
            "Ohne SteuerLLM geht es weiter mit: uv run steuer config set TAX_MODEL " + settings["READ_MODEL"]
        )


def model_digest(modelfile: str) -> str:
    """The `digest` in /api/tags belongs to the description of a model. The file itself is named in FROM."""
    match = re.search(r"^FROM .*sha256[-:]([0-9a-f]{64})\s*$", modelfile, re.MULTILINE)
    return match[1] if match else ""


# command ----------------------------------------------------------------------


def register(commands) -> None:
    parser = commands.add_parser("models", help="Grafikkarte und Sprachmodelle anzeigen")
    parser.add_argument("--check", action="store_true", help="jedes Modell eine kurze Antwort schreiben lassen")
    parser.add_argument("--simulate-vram", type=float, metavar="GB", help="kleinere Grafikkarte nachstellen")
    parser.set_defaults(run=_run)


def _run(args) -> int:
    settings = load()
    simulated = args.simulate_vram
    memory = simulated or memory_gib(settings)
    profile = for_memory(memory)
    found = f"{memory:.0f} GB Grafikspeicher" if memory else "keine Grafikkarte erkannt"
    print(f"Profil: {profile.label} ({'nachgestellt, ' if simulated else ''}{found})")
    if profile.notice:
        print(profile.notice)
    if simulated:
        models = [profile.read_model] + [STEUERLLM] * profile.steuerllm
    else:
        models = needed(Settings(model_settings(profile, False) | settings.values))
    try:
        present = installed(settings)
    except RuntimeError as e:
        print(e)
        return 1
    ok = True
    for model in models:
        if full_name(model) not in present:
            print(f"{short_name(model)}: noch nicht geladen. Das erledigt start.cmd.")
            ok = False
        elif not args.check:
            print(f"{short_name(model)}: geladen ({_number(present[full_name(model)]['size'] / 1e9)} GB)")
        else:
            ok = _try(settings, model, profile, bool(simulated)) and ok
    return 0 if ok else 1


def _try(settings: Settings, model: str, profile: Profile, simulated: bool) -> bool:
    """A short answer, the memory it took and the speed. Afterwards the graphics card is free again."""
    options = {"num_ctx": profile.tax_context if model == STEUERLLM else 8192, "num_predict": 60}
    if simulated and model == STEUERLLM and profile is MEDIUM:
        options["num_gpu"] = 40  # leaves about as many layers to the processor as a 16 GB card does
    question = "Antworte in einem Satz: Was ist eine Rechnung?"
    with _client(settings, 600) as ollama:
        answer = ollama.post(
            "/api/generate",
            json={"model": model, "prompt": question, "stream": False, "think": False, "options": options},
        )
        loaded = {m["name"]: m for m in ollama.get("/api/ps").raise_for_status().json()["models"]}
        ollama.post("/api/generate", json={"model": model, "keep_alive": 0})
    data = answer.json()
    if answer.status_code != 200 or not data.get("response", "").strip():
        print(f"{short_name(model)}: keine Antwort. {data.get('error', '')}")
        return False
    speed = data["eval_count"] / data["eval_duration"] * 1e9
    entry = loaded.get(full_name(model), {"size": 0, "size_vram": 0})
    share = f"{entry['size_vram'] * 100 // entry['size']} % auf der Grafikkarte" if entry["size"] else "nicht messbar"
    print(
        f"{short_name(model)}: antwortet, {_number(entry['size_vram'] / GIB)} GB Grafikspeicher, "
        f"{share}, {speed:.0f} Wortteile pro Sekunde"
    )
    return True
