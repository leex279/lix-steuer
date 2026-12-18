import json
from types import SimpleNamespace

import httpx
import pytest

from steuer import hardware
from steuer.settings import Settings

# Recorded on a PC with an AMD RX 7900 XTX; the first value is the graphics chip inside the processor.
REGISTRY_24_GB = [2147483648, 25753026560]


@pytest.mark.parametrize(
    ("gib", "read_model", "steuerllm", "context"),
    [
        (0, "qwen3.5:4b", False, 4096),
        (8, "qwen3.5:4b", False, 4096),
        (15.98, "qwen3.5:9b", True, 4096),
        (16, "qwen3.5:9b", True, 4096),
        (23.98, "qwen3.5:9b", True, 8192),
        (24, "qwen3.5:9b", True, 8192),
    ],
)
def test_profile_for_graphics_memory(gib, read_model, steuerllm, context):
    profile = hardware.for_memory(gib)
    assert (profile.read_model, profile.steuerllm, profile.tax_context) == (read_model, steuerllm, context)


def test_only_the_medium_card_gets_a_notice_about_speed():
    assert "Minuten" in hardware.for_memory(16).notice
    assert not hardware.for_memory(24).notice


def test_tax_model_needs_licence_and_a_large_enough_card():
    assert hardware.model_settings(hardware.LARGE, True)["TAX_MODEL"] == hardware.STEUERLLM
    assert hardware.model_settings(hardware.LARGE, False)["TAX_MODEL"] == "qwen3.5:9b"
    assert hardware.model_settings(hardware.SMALL, True)["TAX_MODEL"] == "qwen3.5:4b"


@pytest.mark.parametrize(
    ("output", "gib"),
    [
        ("16376\n", 15.99),
        ("8192\r\n24564\r\n", 23.99),  # two cards, Windows line ends
        ("[N/A]\n", 0),
        ("", 0),
    ],
)
def test_nvidia_smi_output(output, gib):
    assert hardware.parse_nvidia_smi(output) == pytest.approx(gib, abs=0.01)


def test_registry_values():
    assert hardware.largest(REGISTRY_24_GB) == pytest.approx(23.98, abs=0.01)
    assert hardware.largest([(17163091968).to_bytes(8, "little")]) == pytest.approx(15.98, abs=0.01)
    assert hardware.largest([]) == 0


def test_detection_order(monkeypatch):
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: "")
    monkeypatch.setattr(hardware, "_registry_values", lambda: REGISTRY_24_GB)
    assert hardware.choose(Settings({})) is hardware.LARGE
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: "16376\n")
    assert hardware.choose(Settings({})) is hardware.MEDIUM
    assert hardware.choose(Settings({"VRAM_GB": "8"})) is hardware.SMALL


def test_wrong_memory_value_is_explained():
    with pytest.raises(RuntimeError, match="VRAM_GB"):
        hardware.memory_gib(Settings({"VRAM_GB": "viel"}))


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "kimi-k2:cloud", "qwen4-cloud:latest"])
def test_cloud_names(model):
    assert hardware.is_cloud(model)


def test_cloud_copy_under_a_harmless_name():
    assert hardware.is_cloud("belege:latest", {"remote_host": "https://ollama.com:443"})
    assert not hardware.is_cloud("qwen3.5:9b", {"name": "qwen3.5:9b"})
    assert not hardware.is_cloud(hardware.STEUERLLM)


@pytest.mark.parametrize(
    "url", ["https://ollama.com", "http://192.168.1.5:11434", "http://host.docker.internal.example.org"]
)
def test_only_this_pc_is_local(url):
    assert not hardware.is_local(url)
    assert hardware.is_local("http://host.docker.internal:11434")


class Ollama:
    """Answers like Ollama and remembers what was asked."""

    def __init__(self, monkeypatch, models=(), events=(), blob=hardware.STEUERLLM_SHA256):
        self.models, self.events, self.blob, self.calls = list(models), list(events), blob, []
        client = lambda settings, timeout=15: httpx.Client(  # noqa: E731
            base_url="http://ollama", transport=httpx.MockTransport(self.answer)
        )
        monkeypatch.setattr(hardware, "_client", client)

    def answer(self, request):
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.url.path, body))
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m, "size": 6.6e9} for m in self.models]})
        if request.url.path == "/api/pull":
            return httpx.Response(200, text="\n".join(json.dumps(e) for e in self.events))
        if request.url.path == "/api/show":
            blobs = "C:\\Ollama\\blobs\\sha256-"
            return httpx.Response(200, json={"modelfile": f"# FROM {hardware.STEUERLLM}\nFROM {blobs}{self.blob}\nX"})
        if request.url.path == "/api/ps":
            return httpx.Response(
                200, json={"models": [{"name": m, "size": 100, "size_vram": 78} for m in self.models]}
            )
        return httpx.Response(200, json={"response": "Ein Beleg.", "eval_count": 9, "eval_duration": 10**9})

    def asked(self, path):
        return [body for called, body in self.calls if called == path]


DONE = [
    {"status": "pulling manifest"},
    {"status": "pulling a", "digest": "a", "total": 4_000_000_000, "completed": 1_000_000_000},
    {"status": "pulling a", "digest": "a", "total": 4_000_000_000, "completed": 4_000_000_000},
    {"status": "success"},
]


def test_pull_loads_only_what_is_missing(monkeypatch, capsys):
    ollama = Ollama(monkeypatch, ["qwen3.5:9b"], DONE)
    hardware.pull(Settings({"READ_MODEL": "qwen3.5:9b", "TAX_MODEL": hardware.STEUERLLM}))
    assert ollama.asked("/api/pull") == [{"model": hardware.STEUERLLM}]
    assert "SteuerLLM: 1,0 von 4,0 GB geladen (25 %)" in capsys.readouterr().out


def test_present_models_need_no_download(monkeypatch):
    ollama = Ollama(monkeypatch, ["qwen3.5:9b"])
    hardware.pull(Settings({"READ_MODEL": "qwen3.5:9b", "TAX_MODEL": "qwen3.5:9b"}))
    assert not ollama.asked("/api/pull")


@pytest.mark.parametrize("events", [[{"status": "pulling manifest"}, {"error": "no space left"}], DONE[:2]])
def test_failed_or_interrupted_download_is_reported(monkeypatch, events):
    Ollama(monkeypatch, [], events)
    with pytest.raises(RuntimeError, match="konnte nicht geladen werden"):
        hardware.pull(Settings({"READ_MODEL": "qwen3.5:9b"}))


def test_ollama_that_does_not_run_is_explained(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused")

    client = httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(refuse))
    monkeypatch.setattr(hardware, "_client", lambda settings, timeout=15: client)
    with pytest.raises(RuntimeError, match="Bitte Ollama starten"):
        hardware.pull(Settings({"READ_MODEL": "qwen3.5:9b"}))


def test_another_steuerllm_file_is_refused(monkeypatch):
    Ollama(monkeypatch, ["qwen3.5:9b", hardware.STEUERLLM], blob="0" * 64)
    with pytest.raises(RuntimeError, match="nicht die geprüfte Fassung"):
        hardware.pull(Settings({"READ_MODEL": "qwen3.5:9b", "TAX_MODEL": hardware.STEUERLLM}))


def test_cloud_model_is_never_pulled(monkeypatch):
    ollama = Ollama(monkeypatch)
    with pytest.raises(RuntimeError, match="Cloud"):
        hardware.pull(Settings({"READ_MODEL": "kimi-k2:cloud"}))
    assert not ollama.asked("/api/pull")


def test_simulated_16_gb_card_limits_only_steuerllm(monkeypatch, capsys):
    ollama = Ollama(monkeypatch, ["qwen3.5:9b", hardware.STEUERLLM])
    monkeypatch.setattr(hardware, "load", lambda: Settings({}))
    assert hardware._run(SimpleNamespace(check=True, simulate_vram=16.0)) == 0
    options = {body["model"]: body["options"] for body in ollama.asked("/api/generate") if "options" in body}
    assert options[hardware.STEUERLLM]["num_gpu"] == 40
    assert options[hardware.STEUERLLM]["num_ctx"] == 4096
    assert "num_gpu" not in options["qwen3.5:9b"]
    assert "78 % auf der Grafikkarte" in capsys.readouterr().out
