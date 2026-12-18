from __future__ import annotations

import subprocess
import sys
import threading
import time
import uuid

import pytest

from steuer import settings as config
from steuer import up
from steuer.settings import Settings


def test_a_second_start_waits_for_the_first(capsys):
    """The person opens the program and clicks „Neu starten“ while it still brings the services back."""
    settings = Settings({"COMPOSE_PROJECT_NAME": f"steuer-test-{uuid.uuid4().hex}"})
    order, working = [], threading.Event()

    def first():
        with up.alone(settings), up.alone(settings):  # `up` holds it and calls `apply`, which asks again
            working.set()
            time.sleep(0.3)
            order.append("first")

    thread = threading.Thread(target=first)
    thread.start()
    working.wait()
    with up.alone(settings):
        order.append("second")
    thread.join()
    assert order == ["first", "second"] and "anderer Start" in capsys.readouterr().out


def test_a_start_that_was_stopped_blocks_nobody():
    name = f"steuer-test-{uuid.uuid4().hex}"
    program = f"""
import time
from steuer import up
from steuer.settings import Settings
with up.alone(Settings({{"COMPOSE_PROJECT_NAME": "{name}"}})):
    print("working", flush=True)
    time.sleep(60)
"""
    with subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE) as child:
        assert child.stdout.readline().strip() == b"working"
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(child.pid)], capture_output=True, check=True)
        with up.alone(Settings({"COMPOSE_PROJECT_NAME": name})):
            pass


def test_a_start_that_waited_uses_the_settings_of_the_first(tmp_path, monkeypatch):
    """The first one may have moved a port. With the old one, the second waited ten minutes for nobody."""
    monkeypatch.setenv("STEUER_ENV", str(tmp_path / ".env"))
    config.save({"COMPOSE_PROJECT_NAME": f"steuer-test-{uuid.uuid4().hex}", "PORT_ARCHIV": "18010"})
    early = config.load()
    config.save({"PORT_ARCHIV": "18020"})
    monkeypatch.setattr(up, "_compose", lambda *args: None)

    def wait(url, what):
        raise RuntimeError(url)

    monkeypatch.setattr(up, "_wait", wait)
    with pytest.raises(RuntimeError, match="18020"):
        up.apply(early)
