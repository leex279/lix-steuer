"""Folder rules, questions, `config set` and the order of `steuer up`. Docker and Ollama are never touched."""

import _winapi
import argparse
import socket
import sys
from types import ModuleType

import pytest

from steuer import doctor, hardware, settings, startpage, up, wizard
from steuer.settings import DEFAULTS, ROOT, SECRET_KEYS, Settings

FOLDERS = {"ARCHIVE_DIR": "archiv", "INBOX_DIR": "eingang", "REPORT_DIR": "berichte", "BACKUP_DIR": "sicherung"}


@pytest.fixture(autouse=True)
def pc(tmp_path, monkeypatch):
    """A made-up PC: own .env, own Documents folder, a 24 GB card, nothing from the real one."""
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    monkeypatch.setattr(wizard, "_personal_folders", lambda: [tmp_path / "Dokumente", tmp_path / "Desktop"])
    monkeypatch.setattr(hardware, "memory_gib", lambda s: float(s.get("VRAM_GB") or 24))
    (tmp_path / "Dokumente").mkdir()


@pytest.fixture
def make(tmp_path):
    """Settings with good folders; arguments replace single ones."""

    def _make(**changes):
        values = {key: str(tmp_path / name) for key, name in FOLDERS.items()} | {"AUTOSTART": "nein"}
        return Settings(values | {"DATA_DIR": str(tmp_path / "data")} | {k: str(v) for k, v in changes.items()})

    return _make


def run(*args):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers()
    for module in (wizard, up):
        module.register(commands)
    parsed = parser.parse_args(args)
    return parsed.run(parsed)


def answers(monkeypatch, *given):
    left = list(given)
    monkeypatch.setattr("builtins.input", lambda question="": left.pop(0))
    return left


# rules for folders -------------------------------------------------------------


def test_new_folders_are_accepted_and_prepared(make, tmp_path):
    assert wizard.check_dirs(make()) == []
    wizard.prepare_dirs(make())
    for name in (*FOLDERS.values(), "sicherung/excel", "data/worker"):
        assert (tmp_path / name).is_dir()
    assert list((tmp_path / "eingang").iterdir()) == [], "a marker in the drop folder would itself be archived"


@pytest.mark.parametrize("key", ["ARCHIVE_DIR", "INBOX_DIR", "REPORT_DIR", "BACKUP_DIR"])
def test_folder_with_foreign_files_is_refused_and_unchanged(make, tmp_path, key):
    foreign = tmp_path / FOLDERS[key] / "Belege 2024"
    foreign.mkdir(parents=True)
    (foreign / "rechnung.pdf").write_text("x")
    problems = wizard.check_dirs(make())
    assert len(problems) == 1 and problems[0].startswith(wizard.LABELS[key])
    assert "rechnung" not in problems[0]
    assert (foreign / "rechnung.pdf").read_text() == "x"


def test_own_folders_with_files_are_accepted_until_the_marker_is_gone(make, tmp_path):
    wizard.prepare_dirs(make())
    for name in ("archiv", "eingang", "berichte", "sicherung"):
        (tmp_path / name / "datei.pdf").touch()
    assert wizard.check_dirs(make()) == []
    (tmp_path / "data" / "ordner.json").unlink()
    problems = wizard.check_dirs(make())
    assert [p.split(":")[0] for p in problems] == [wizard.LABELS[key] for key in wizard.OWNED]


def test_another_folder_does_not_inherit_the_marker(make, tmp_path):
    wizard.prepare_dirs(make())
    (tmp_path / "ablage").mkdir()
    (tmp_path / "ablage" / "beleg.pdf").touch()
    assert "entfernt" in wizard.check_dirs(make(INBOX_DIR=tmp_path / "ablage"))[0]


def test_hidden_windows_files_do_not_count(make, tmp_path):
    (tmp_path / "eingang").mkdir()
    (tmp_path / "eingang" / "desktop.ini").touch()
    assert wizard.check_dirs(make()) == []


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("INBOX_DIR", "archiv"),
        ("INBOX_DIR", "ARCHIV/neu"),  # Windows ignores case
        ("BACKUP_DIR", "archiv/sicherung"),
        ("REPORT_DIR", "eingang/berichte"),
        ("INBOX_DIR", "archiv/../berichte"),
        ("INBOX_DIR", "data/eingang"),
    ],
)
def test_folders_inside_one_another_are_refused(make, tmp_path, key, name):
    assert len(wizard.check_dirs(make(**{key: tmp_path / name}))) == 1


def test_existing_folders_must_not_contain_ours(make, tmp_path):
    assert any("liegt im anderen" in p for p in wizard.check_dirs(make(IMPORT_DIRS=tmp_path)))
    (tmp_path / "archiv" / "excel").mkdir(parents=True)
    assert any("liegt im anderen" in p for p in wizard.check_dirs(make(EXCEL_DIR=tmp_path / "archiv" / "excel")))


def test_excel_lists_may_lie_between_old_documents(make, tmp_path):
    lists = tmp_path / "alte belege" / "listen"
    lists.mkdir(parents=True)
    assert wizard.check_dirs(make(EXCEL_DIR=lists, IMPORT_DIRS=lists.parent)) == []
    assert wizard.check_dirs(make(EXCEL_DIR=lists, IMPORT_DIRS=lists)) == []


def test_a_link_to_the_archive_is_noticed(make, tmp_path):
    (tmp_path / "archiv").mkdir()
    _winapi.CreateJunction(str(tmp_path / "archiv"), str(tmp_path / "eingang"))
    assert any("derselbe Ordner" in p for p in wizard.check_dirs(make()))


def test_main_folders_and_drives_are_refused(make, tmp_path):
    for bad in (tmp_path / "Dokumente", tmp_path.anchor):
        assert any("Hauptordner" in p for p in wizard.check_dirs(make(INBOX_DIR=bad)))
    assert wizard.check_dirs(make(INBOX_DIR=tmp_path / "Dokumente" / "Eingang")) == []


def test_missing_places_are_explained(make, tmp_path):
    assert "nicht vorhanden" in wizard.check_dirs(make(IMPORT_DIRS=tmp_path / "gibt es nicht"))[0]
    assert "Netzwerk" in wizard.check_dirs(make(BACKUP_DIR=r"\\nas\sicherung"))[0]


def test_warnings_for_same_drive_and_cloud_folder(make, tmp_path):
    assert "demselben Laufwerk" in wizard.warnings(make())[0]
    assert any("Internet" in w for w in wizard.warnings(make(ARCHIVE_DIR=tmp_path / "OneDrive - Privat" / "Archiv")))


def test_clean_path():
    assert wizard.clean_path(' "D:\\Meine Belege\\" ') == "D:\\Meine Belege"
    for bad in ("Belege", "D:\\Müller's Belege", "D:\\a;b", ""):
        with pytest.raises(ValueError):
            wizard.clean_path(bad)


# ports -------------------------------------------------------------------------


@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0"])
def test_used_port_gets_the_next_free_one_unless_it_is_ours(make, address):
    with socket.socket() as other:
        other.bind((address, 0))
        other.listen()
        port = other.getsockname()[1]
        chosen = int(wizard.port_changes(make(PORT_ARCHIV=port), set())["PORT_ARCHIV"])
        assert chosen > port and not wizard.port_in_use(chosen)
        assert "PORT_ARCHIV" not in wizard.port_changes(make(PORT_ARCHIV=port), {port})


# config set --------------------------------------------------------------------


def test_names_are_documented_and_never_secret():
    assert not wizard.NAMES & SECRET_KEYS
    assert set(DEFAULTS) <= wizard.NAMES
    example = (ROOT / ".env.example").read_text("utf-8")
    documented = settings.parse("\n".join(line.removeprefix("# ") for line in example.splitlines()))
    assert documented.keys() == wizard.NAMES
    assert settings.parse(example) == {}, "a copied example must not switch off the questions"
    for key in DEFAULTS.keys() - {"TAX_MODEL", "IMPORT_DIRS"}:
        assert documented[key] == DEFAULTS[key]


def test_config_set_refuses_secrets_without_showing_them(capsys):
    settings.save({"ADMIN_PASSWORD": "alt-geheim"})
    assert run("config", "set", "admin_password", "neu-geheim") == 1
    out = capsys.readouterr()
    assert "ADMIN_PASSWORD ist geheim" in out.out
    assert "neu-geheim" not in out.out + out.err and "alt-geheim" not in out.out + out.err
    assert settings.load()["ADMIN_PASSWORD"] == "alt-geheim"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GIBTS_NICHT", "1"),
        ("READ_MODEL", "gpt-oss:120b-cloud"),
        ("TAX_MODEL", hardware.STEUERLLM),  # needs the licence question
        ("OLLAMA_URL", "https://ollama.com"),
        ("PORT_CHAT", "8010"),  # already the archive
        ("PORT_CHAT", "80"),
        ("INBOX_DIR", "Belege"),
        ("VRAM_GB", "viel"),
        ("AUTOSTART", "vielleicht"),
        ("COMPOSE_PROJECT_NAME", "Mein Archiv"),
    ],
)
def test_config_set_refuses_bad_values(name, value):
    assert run("config", "set", name, value) == 1
    assert not settings.env_path().exists()


def test_config_set_never_accepts_a_drop_folder_with_files(make, tmp_path):
    settings.save(make().values)
    (tmp_path / "ablage").mkdir()
    (tmp_path / "ablage" / "beleg.pdf").touch()
    assert run("config", "set", "INBOX_DIR", str(tmp_path / "ablage")) == 1
    assert settings.load()["INBOX_DIR"] == str(tmp_path / "eingang")
    assert run("config", "set", "INBOX_DIR", str(tmp_path / "neu") + "\\") == 0
    assert settings.load()["INBOX_DIR"] == str(tmp_path / "neu")


def test_archive_cannot_move_once_ithas_documents(make, tmp_path):
    settings.save(make().values)
    wizard.prepare_dirs(make())
    assert run("config", "set", "ARCHIVE_DIR", str(tmp_path / "neu1")) == 0
    settings.save(make().values)
    (tmp_path / "archiv" / "documents" / "originals" / "2025").mkdir(parents=True)
    (tmp_path / "archiv" / "documents" / "originals" / "2025" / "beleg.pdf").touch()
    assert run("config", "set", "ARCHIVE_DIR", str(tmp_path / "neu2")) == 1
    assert settings.load()["ARCHIVE_DIR"] == str(tmp_path / "archiv")


def test_other_graphics_memory_changes_the_models_and_keeps_the_licence():
    settings.save({"READ_MODEL": "qwen3.5:9b", "TAX_MODEL": hardware.STEUERLLM, "TAX_CONTEXT": "8192"})
    assert run("config", "set", "VRAM_GB", "16") == 0
    assert (settings.load()["TAX_MODEL"], settings.load()["TAX_CONTEXT"]) == (hardware.STEUERLLM, "4096")
    assert run("config", "set", "VRAM_GB", "8") == 0
    assert settings.load()["TAX_MODEL"] == settings.load()["READ_MODEL"] == "qwen3.5:4b"


# questions ---------------------------------------------------------------------


def test_enter_takes_every_suggestion(monkeypatch, tmp_path):
    monkeypatch.setattr(wizard, "_other_drives", lambda base: "")
    left = answers(monkeypatch, "", "", "", "", "j", "", "", "", "", "")
    changes = wizard.ask(Settings({"DATA_DIR": str(tmp_path / "data")}))
    base = tmp_path / "Dokumente" / "Steuer-Assistent"
    assert changes["ARCHIVE_DIR"] == str(base / "Archiv") and changes["INBOX_DIR"] == str(base / "Eingang")
    assert changes["EXCEL_DIR"] == changes["IMPORT_DIRS"] == ""
    assert changes["TAX_MODEL"] == changes["READ_MODEL"] == "qwen3.5:9b", "no answer is not a yes to the licence"
    assert changes["AUTOSTART"] == "ja" and left == []
    assert not wizard.open_questions(Settings(changes))


def test_only_open_questions_are_asked_again(monkeypatch, make):
    values = {**make().values, "EXCEL_DIR": "", "IMPORT_DIRS": "", "READ_MODEL": "eigenes:1b"}
    answers(monkeypatch, "", "j")  # graphics card, licence
    changes = wizard.ask(Settings(values))
    assert changes == {"TAX_MODEL": hardware.STEUERLLM, "TAX_CONTEXT": "8192"}


def test_shortcuts_are_asked_once_also_on_an_existing_installation(monkeypatch, make, capsys):
    values = make(EXCEL_DIR="", IMPORT_DIRS="", READ_MODEL="a", TAX_MODEL="a", AUTOSTART="").values
    assert wizard.open_questions(Settings(values))
    answers(monkeypatch, "n")
    assert wizard.ask(Settings(values)) == {"AUTOSTART": "nein"}
    assert not wizard.open_questions(Settings(values | {"AUTOSTART": "nein"}))
    assert wizard.ask_autostart(Settings(values | {"AUTOSTART": "nein"})) == {}


def test_private_part_asks_for_the_shortcuts(monkeypatch, make):
    settings.save(make(READ_MODEL="a", TAX_MODEL="a", AUTOSTART="", VRAM_GB="8", PORT_ARCHIV="1").values)
    monkeypatch.setattr(wizard, "need_window", lambda: None)
    monkeypatch.setattr(wizard, "ask_properties", lambda s: None)
    left = answers(monkeypatch, "j")
    assert run("privat") == 0 and left == []
    assert settings.load()["AUTOSTART"] == "ja"


def test_bad_folder_is_asked_again(monkeypatch, make, tmp_path, capsys):
    values = {k: v for k, v in make(EXCEL_DIR="", IMPORT_DIRS="", READ_MODEL="a", TAX_MODEL="a").values.items()}
    del values["INBOX_DIR"]
    answers(monkeypatch, "Belege", str(tmp_path / "archiv" / "x"), str(tmp_path / "eingang"))
    assert wizard.ask(Settings(values)) == {"INBOX_DIR": str(tmp_path / "eingang")}
    out = capsys.readouterr().out
    assert "ganzen Pfad" in out and "liegt im anderen" in out


def test_several_import_folders_are_checked_against_each_other(monkeypatch, make, tmp_path):
    (tmp_path / "alt" / "2024").mkdir(parents=True)
    (tmp_path / "alt2").mkdir()
    values = make(EXCEL_DIR="", READ_MODEL="a", TAX_MODEL="a").values
    answers(monkeypatch, str(tmp_path / "alt"), str(tmp_path / "alt" / "2024"), str(tmp_path / "alt2"), "")
    assert wizard.ask(Settings(values)) == {"IMPORT_DIRS": f"{tmp_path / 'alt'};{tmp_path / 'alt2'}"}


def test_wrong_graphics_memory_can_be_corrected(monkeypatch, make):
    answers(monkeypatch, "n", "viel", "8")
    changes = wizard.ask(Settings(make(EXCEL_DIR="", IMPORT_DIRS="").values))
    assert changes["VRAM_GB"] == "8"
    assert changes["TAX_MODEL"] == changes["READ_MODEL"] == "qwen3.5:4b"


# steuer up ---------------------------------------------------------------------


@pytest.fixture
def stack(monkeypatch):
    """Everything `up` starts, replaced by a list of what happened."""
    log = []
    for name in ("provision", "chat_setup"):
        module = ModuleType(f"steuer.{name}")
        module.run = lambda s, name=name: log.append(name)
        monkeypatch.setitem(sys.modules, f"steuer.{name}", module)
        monkeypatch.setattr(f"steuer.{name}", module, raising=False)
    monkeypatch.setattr(doctor, "docker_running", lambda: True)
    monkeypatch.setattr(doctor, "containers", lambda: [])
    monkeypatch.setattr(doctor, "run", lambda s: log.append("doctor") or 0)
    monkeypatch.setattr(up, "_compose", lambda *args: log.append(" ".join(args)))
    monkeypatch.setattr(up, "_wait", lambda url, what: log.append(f"wait {what}"))
    monkeypatch.setattr(up, "_database_exists", lambda s: False)
    monkeypatch.setattr(hardware, "pull", lambda s, count: log.append("pull"))
    monkeypatch.setattr(wizard, "port_changes", lambda s, ours: {})
    monkeypatch.setattr(startpage, "running", lambda s: False)
    monkeypatch.setattr(startpage, "start", lambda s: log.append("page"))
    monkeypatch.setattr(startpage, "renew", lambda s: log.append("renew page"))
    monkeypatch.setattr(startpage, "shortcuts", lambda s: log.append("shortcuts"))
    monkeypatch.setattr(startpage, "open_page", lambda s: log.append("browser"))
    return log


def test_up_names_every_missing_value(stack, capsys):
    settings.save({"ARCHIVE_DIR": "C:\\x"})
    assert run("up", "--non-interactive") == 2
    out = capsys.readouterr().out
    assert all(key in out for key in ("INBOX_DIR", "REPORT_DIR", "BACKUP_DIR")) and "ARCHIVE_DIR" not in out
    assert stack == []


def test_up_runs_in_order_and_a_second_run_changes_nothing(stack, make, tmp_path, capsys):
    settings.save(make().values)
    assert run("up", "--non-interactive") == 0
    steps = [
        *("page", "shortcuts", "pull", "up -d", "wait Das Archiv", "provision"),
        *("--profile apps up -d --build", "wait Der Chat", "chat_setup", "doctor"),
    ]
    assert stack == steps
    env = settings.env_path().read_text("utf-8")
    access = (tmp_path / "data" / "zugangsdaten.txt").read_text("utf-8")
    stack.clear()
    assert run("up", "--non-interactive") == 0
    assert stack == ["renew page", *steps]
    assert settings.env_path().read_text("utf-8") == env
    assert (tmp_path / "data" / "zugangsdaten.txt").read_text("utf-8") == access

    values = settings.load().values
    generated = {k: values.get(k) for k in SECRET_KEYS if not k.endswith("_TOKEN")}
    assert all(generated.values()) and len(set(generated.values())) == len(generated)
    assert generated["ADMIN_PASSWORD"] in access and generated["BACKUP_PASSPHRASE"] in access
    assert f"http://127.0.0.1:8020/#schluessel={generated['START_KEY']}" in access
    out = capsys.readouterr()
    assert not any(secret in out.out + out.err for secret in generated.values())


def test_up_keeps_existing_passwords(stack, make):
    settings.save(make(ADMIN_PASSWORD="schon-da", DB_PASSWORD="auch-da").values)
    assert run("up", "--non-interactive") == 0
    assert settings.load()["ADMIN_PASSWORD"] == "schon-da" and settings.load()["DB_PASSWORD"] == "auch-da"


def test_up_does_not_lock_out_an_existing_database(stack, make, monkeypatch, capsys):
    settings.save(make().values)
    monkeypatch.setattr(up, "_database_exists", lambda s: True)
    assert run("up", "--non-interactive") == 1
    assert "COMPOSE_PROJECT_NAME" in capsys.readouterr().out
    assert "DB_PASSWORD" not in settings.load().values and stack == []


def test_up_stops_before_docker_gets_a_folder_with_files(stack, make, tmp_path):
    (tmp_path / "eingang").mkdir()
    (tmp_path / "eingang" / "beleg.pdf").touch()
    settings.save(make().values)
    assert run("up", "--non-interactive") == 1
    assert stack == [] and (tmp_path / "eingang" / "beleg.pdf").exists()


def test_first_start_asks_about_properties_and_mail_and_later_ones_do_not(stack, make, monkeypatch, tmp_path):
    settings.save(make(EXCEL_DIR="", IMPORT_DIRS="", READ_MODEL="a", TAX_MODEL="a").values)
    monkeypatch.setattr(up, "config_dir", lambda: tmp_path)  # this PC may have a list of properties
    monkeypatch.setattr(wizard, "need_window", lambda: None)
    for name in ("ask_properties", "ask_mail"):
        monkeypatch.setattr(wizard, name, lambda s, name=name: stack.append(name))
    assert run("up") == 0
    assert stack[0] == "ask_properties"
    assert stack[-3:] == ["doctor", "ask_mail", "browser"]
    (tmp_path / "data" / "leser.env").touch()  # provision wrote it
    stack.clear()
    assert run("up") == 0
    assert "ask_mail" not in stack and "ask_properties" not in stack and stack[-1] == "browser"


def test_up_names_the_open_question_without_asking(stack, make, capsys):
    settings.save(make(AUTOSTART="").values)
    assert run("up", "--non-interactive") == 0
    assert "config set AUTOSTART ja" in capsys.readouterr().out
    settings.save({"AUTOSTART": "nein"})
    assert run("up", "--non-interactive") == 0
    assert "AUTOSTART" not in capsys.readouterr().out


def test_up_names_a_free_port(stack, make, monkeypatch, capsys):
    settings.save(make().values)
    monkeypatch.setattr(wizard, "port_changes", lambda s, ours: {"PORT_CHAT": "8041"})
    assert run("up", "--non-interactive") == 1
    assert "uv run steuer config set PORT_CHAT 8041" in capsys.readouterr().out
    assert "up -d" not in stack


def test_page_runs_again_although_the_start_stops_at_docker(stack, make, monkeypatch, capsys):
    settings.save(make(START_KEY="schon-da").values)
    monkeypatch.setattr(doctor, "docker_running", lambda: False)
    assert run("up", "--non-interactive") == 1
    assert stack == ["renew page"] and "Docker Desktop läuft nicht" in capsys.readouterr().out


def test_a_page_that_cannot_be_renewed_does_not_stop_the_start(stack, make, monkeypatch):
    def broken(s):
        raise RuntimeError("Port 8020 ist belegt")

    settings.save(make(START_KEY="schon-da").values)
    monkeypatch.setattr(startpage, "renew", broken)
    assert run("up", "--non-interactive") == 0


@pytest.mark.parametrize("ours", [True, False])
def test_port_of_the_page_is_ours_only_with_the_proof(stack, make, monkeypatch, ours):
    asked = []
    monkeypatch.setattr(startpage, "running", lambda s: ours)
    monkeypatch.setattr(wizard, "port_changes", lambda s, own: asked.append(own) or {})
    up.free_ports(make(), agree=lambda question: False)
    assert asked == [{8020} if ours else set()]
