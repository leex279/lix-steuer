"""The setup file is given away, so nothing of a real installation may get into it."""

import json
import subprocess
from pathlib import Path

import pytest

from scripts import paket


@pytest.fixture
def repository(tmp_path, monkeypatch):
    def git(*args):
        who = ["-c", "user.name=Beispiel", "-c", "user.email=beispiel@example.com"]
        subprocess.run(["git", *who, *args], cwd=tmp_path, check=True, capture_output=True)

    monkeypatch.setattr(paket, "ROOT", tmp_path)
    git("init")
    for name in ("compose.yaml", "tests/test_x.py", "desktop/Cargo.toml", "config/objekte.example.yaml"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")
    git("add", "-A")
    git("commit", "-m", "x")
    return git


def test_only_committed_files_that_are_needed(repository, tmp_path):
    for name in (".env", "config/objekte.yaml", "Notiz.txt"):
        (tmp_path / name).write_text("geheim")
    names = paket.export("HEAD", tmp_path / "ziel", paket.NOT_NEEDED)
    files = {
        path.relative_to(tmp_path / "ziel").as_posix() for path in (tmp_path / "ziel").rglob("*") if path.is_file()
    }
    assert files == set(names) == {"compose.yaml", "config/objekte.example.yaml"}


@pytest.mark.parametrize("name", [".env", "data/zugangsdaten.txt", "config/objekte.yaml"])
def test_a_private_file_that_was_committed_by_mistake_stops_the_build(repository, tmp_path, name):
    (tmp_path / name).parent.mkdir(exist_ok=True)
    (tmp_path / name).write_text("geheim")
    repository("add", "-f", name)
    repository("commit", "-m", "Versehen")
    with pytest.raises(SystemExit, match=name):
        paket.export("HEAD", tmp_path / "ziel")
    assert not (tmp_path / "ziel").exists()


def test_windows_keeps_the_name_and_people_see_the_title(tmp_path, monkeypatch):
    from PIL import Image

    (tmp_path / "marke").mkdir()
    Image.new("RGB", (256, 256)).save(tmp_path / "marke/logo.png")
    built = []

    def export(ref, folder, without=()):
        (folder / "desktop/icons").mkdir(parents=True)
        (folder / "desktop/installer.nsh").write_text("\ufeff; Überschrift", "utf-8")
        (folder / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
        (folder / "desktop/tauri.conf.json").write_text('{"productName": "Neutral"}')
        return []

    def run(command, cwd, env, check):
        work = cwd.parents[1]
        hooks = (work / "source/desktop/installer.nsh").read_text("utf-8")
        own = json.loads((work / "marke.json").read_text("utf-8"))
        built.append((json.loads((work / "paket.json").read_text("utf-8")), hooks, own))
        bundle = Path(env["CARGO_TARGET_DIR"]) / "release/bundle/nsis"
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "Beispiel_1.2.3_x64-setup.exe").write_bytes(b"x")

    monkeypatch.setattr(paket, "export", export)
    monkeypatch.setattr(paket, "fetch_uv", lambda target: None)
    monkeypatch.setattr(paket.shutil, "which", lambda name: name)
    monkeypatch.setattr(paket.subprocess, "run", run)
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "target"))
    chosen = {"name": "Beispiel", "identifier": "test.beispiel"}
    updates = {"address": "https://beispiel.test/update.txt", "key": "ab"}
    for n, given in enumerate((chosen, chosen | {"title": "Beispiel Müller", "updates": updates})):
        (tmp_path / "marke/marke.json").write_text(json.dumps(given))
        paket.build("HEAD", tmp_path / "marke", tmp_path / "out", tmp_path / f"work{n}")
    for (config, hooks, own), title, more in zip(
        built, ("Beispiel", "Beispiel Müller"), ({}, {"updates": updates}), strict=True
    ):
        assert config["productName"] == config["mainBinaryName"] == config["bundle"]["publisher"] == "Beispiel"
        assert config["app"]["windows"][0]["title"] == title and own == {"title": title} | more
        assert config["bundle"]["resources"]["../../marke.json"] == "marke.json"
        assert hooks == f'\ufeff!define SHOWN_NAME "{title}"\n; Überschrift'
