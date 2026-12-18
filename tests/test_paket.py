"""The setup file is given away, so nothing of a real installation may get into it."""

import subprocess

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
