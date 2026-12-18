import json
import shutil
import subprocess

import pytest

from steuer import settings
from steuer.wizard import clean_path

PATHS = [
    r"C:\Steuer",
    r"D:\Büro Müller & Söhne\Belege ä ö ü ß",
    r"D:\Kosten $HOME ${PATH} $$ 100%\neu\table",
    r"D:\Ordner #1 = alt",
    "D:\\mit Schrägstrich am Ende\\",
]


@pytest.mark.parametrize("typed", PATHS)
def test_env_round_trip(tmp_path, typed):
    path = clean_path(typed)
    env = tmp_path / ".env"
    settings.save({"ARCHIVE_DIR": path, "PORT_CHAT": "8040"}, env)
    assert settings.load(env)["ARCHIVE_DIR"] == path == typed.rstrip("\\")


@pytest.mark.skipif(not shutil.which("docker"), reason="needs the docker command, not a running Docker")
@pytest.mark.parametrize("typed", PATHS)
def test_compose_reads_the_same_value(tmp_path, typed):
    env, file = tmp_path / ".env", tmp_path / "compose.yaml"
    settings.save({"ARCHIVE_DIR": clean_path(typed), "PORT_CHAT": "8040"}, env)
    file.write_text('services: {x: {image: x, environment: {A: "${ARCHIVE_DIR}", B: "${PORT_CHAT}"}}}', "utf-8")
    command = ["docker", "compose", "-p", "steuer-env", "--env-file", str(env), "-f", str(file), "config"]
    done = subprocess.run([*command, "--format", "json"], capture_output=True, check=True, encoding="utf-8")
    values = json.loads(done.stdout)["services"]["x"]["environment"]
    # `config` writes a literal $ as $$, so that its output could be used as a Compose file again.
    assert values["A"].replace("$$", "$") == settings.load(env)["ARCHIVE_DIR"]
    assert values["B"] == "8040"


def test_save_keeps_comments_and_other_values(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# Notiz\nPORT_CHAT='8040'\nDB_PASSWORD='geheim'\n", "utf-8")
    settings.save({"PORT_CHAT": "8041", "EXCEL_DIR": ""}, env)
    assert env.read_text("utf-8").splitlines() == [
        "# Notiz",
        "PORT_CHAT='8041'",
        "DB_PASSWORD='geheim'",
        "EXCEL_DIR=''",
    ]


def test_settings_do_not_show_values():
    assert "geheim" not in repr(settings.Settings({"DB_PASSWORD": "geheim"}))
